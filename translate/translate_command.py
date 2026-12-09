"""Top-level orchestration for the `ink translate` command."""
import sys
from contextlib import suppress
from enum import Enum, auto
from typing import Dict, List, Union

import config
from common_utils import select_in_list, cancel_ink_command
from translate.ai_client import generate_translations
from translate.extractor import parse_response
from translate.languages import get_languages_for_project
from translate.prompt_builder import construct_prompt, is_plural_mode
from translate.spinner import Spinner
from translate.translation import LocaleEntry, Translations
from translate.uploader import upload_translations, is_key_already_present
from translate.validation import (
    TranslationConsistencyError,
    verify_seed_consistency, has_single_locale,
)

SeedValue = Union[str, Dict[str, str]]


def _seeds_to_translations(seeds: Dict[str, SeedValue]) -> Translations:
    entries = {}
    for lang, value in seeds.items():
        if isinstance(value, str):
            entries[lang] = LocaleEntry(singular=value)
        else:
            entries[lang] = LocaleEntry(plurals=dict(value))
    return Translations(entries=entries)


def _merge_translations(seeds: Translations, generated: Translations) -> Translations:
    merged = dict(seeds.entries)
    for lang, entry in generated.entries.items():
        merged.setdefault(lang, entry)
    return Translations(entries=merged)


def print_summary(string_key: str, full: Translations, string_tags: List[str], key_exists: bool) -> None:
    print()
    for lang, entry in full.entries.items():
        print(f"{lang}: {format_locale_entry(entry)}")
    print()
    print(f"id: {string_key}")
    print(f"tags: {string_tags}")
    if key_exists:
        print("⚠️  This key already exists on Loco, its translations will be updated")
    print()


def format_locale_entry(entry: LocaleEntry) -> str:
    if entry.is_plural():
        return "\n" + "\n".join([f"    {form}: {plural}" for form, plural in entry.plurals.items()])
    else:
        return entry.singular


def run(args) -> None:
    languages = get_languages_for_project(args.project)
    seeds: Dict[str, SeedValue] = getattr(args, "seeds", None) or {}
    if args.core:
        loco_api_key = config.get_global("loco", "core_key")
    else:
        loco_api_key = config.manually_get_project(args.project, "loco", "loco_key")

    # Automatically read piped stdin as the translation from the API if they match the pattern
    if not sys.stdin.isatty():
        stdin_text = sys.stdin.read().strip()
        # Reattaches stdin to the terminal so the prompts can still read answers after the piped input. Keeps the
        # exhausted stdin even when no terminal exists, in case an agent runs the command with every answer passed as
        # arguments.
        with suppress(OSError):
            sys.stdin = open("/dev/tty")

        if stdin_text:
            parsed = parse_response(stdin_text, languages)

            if len(parsed.entries) > 0:  # Only override seeds with stdin if there's at least one valid translation
                stdin_seeds: Dict[str, SeedValue] = {}
                for language, entry in parsed.entries.items():
                    if entry.is_plural():
                        stdin_seeds[language] = entry.plurals
                    else:
                        stdin_seeds[language] = entry.singular

                seeds = stdin_seeds

    string_key: str = args.key
    string_tags: List[str] = list(args.tags or [])

    try:
        verify_seed_consistency(seeds)
    except TranslationConsistencyError as exc:
        print(f"Invalid seed translations:\n{exc}")
        raise SystemExit(1)

    unknown = [lang for lang in seeds.keys() if lang not in languages]
    if unknown:
        print(
            "Some seed languages are not part of this project's language list "
            f"({', '.join(languages)}): {', '.join(sorted(unknown))}"
        )
        raise SystemExit(1)

    are_seeds_single_locale = has_single_locale(seeds)
    if are_seeds_single_locale:
        prompt = (
            "\nOnly one locale was provided. This will reduce translation quality and cause ambiguity for words with multiple "
            "meanings. Do you want to continue? [y/N]: "
        )
        should_continue = (input(prompt).lower() or "n") == "y"
        if not should_continue:
            raise SystemExit(1)

    if string_key is None:
        string_key = input("Input the string ID to use (ex: sentFilesTitle): ")

    if string_key == "":
        print("Empty string ID is not authorized")
        raise SystemExit(1)

    key_exists = is_key_already_present(string_key, loco_api_key)

    if len(string_tags) == 0:
        choices = ["android, ios", "android", "custom tags…"]
        tag_choice = select_in_list("Select tags for this string", choices)
        if tag_choice == "custom tags…":
            tag_choice = input("Input the coma separated tags (ex: android, ios, my kSuite): ")

        string_tags = [el.strip() for el in tag_choice.split(",")]

    seeds_translations = _seeds_to_translations(seeds)
    missing = seeds_translations.missing_languages(languages)

    response_text = None
    if missing:
        prompt = construct_prompt(seeds, languages, args.context)
        spinner_style = config.get_global("spinner", "type", raise_error=False) or "random"
        spinner = Spinner(spinner_style, "Generating translations…")
        spinner.start()
        response_text = generate_translations(prompt)
        spinner.stop()
        generated_translations = parse_response(response_text, languages)

        # Re-verify the AI output using the same rules so a bad model response
        # fails fast with a clear error.
        generated_seeds: Dict[str, SeedValue] = {}
        for lang, entry in generated_translations.entries.items():
            if entry.is_plural():
                generated_seeds[lang] = dict(entry.plurals)
            else:
                generated_seeds[lang] = entry.singular

        if generated_seeds:
            try:
                verify_seed_consistency(generated_seeds)
            except TranslationConsistencyError as exc:
                print(f"AI response failed validation:\n{exc}")
                raise SystemExit(1)

        # Make sure the AI mode matches the seed mode (uniform mode invariant).
        seed_is_plural = is_plural_mode(seeds)
        if generated_seeds and is_plural_mode(generated_seeds) != seed_is_plural:
            print(
                "AI response mode (singular/plural) does not match the seed mode."
            )
            raise SystemExit(1)

        full = _merge_translations(seeds_translations, generated_translations)
    else:
        full = seeds_translations

    still_missing = full.missing_languages(languages)
    if still_missing:
        print(
            "\n"
            "Translations are missing for the following languages after AI "
            f"generation: {', '.join(still_missing)}"
            "\n\n"
            "AI ouput:"
            f"{response_text}"
        )
        raise SystemExit(1)

    print_summary(string_key, full, string_tags, key_exists)
    if args.upload_mode == UploadMode.DRY_RUN:
        return

    if args.upload_mode == UploadMode.CONFIRM:
        is_valid = (input("Are the following translations correct? [Y/n]: ").lower() or "y") == "y"
        if not is_valid:
            cancel_ink_command()

    upload_translations(string_key, full, string_tags, loco_api_key)

    print(f"\nTranslations {'updated' if key_exists else 'uploaded'} successfully")


class UploadMode(Enum):
    CONFIRM = auto()
    SKIP_CONFIRMATION = auto()
    DRY_RUN = auto()
