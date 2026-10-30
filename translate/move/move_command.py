"""`ink locomove`: copy keys between two Loco projects, then optionally delete the source keys."""
import xml.etree.ElementTree as ET

import requests

import config
from translate.move import auto
from translate.uploader import is_key_already_present, exit_if_missing_write_permission

_LOCO_API = "https://localise.biz/api"

ET.register_namespace("xliff", "urn:oasis:names:tc:xliff:document:1.2")


def _api_key(project):
    if project == "core":
        return config.get_global("loco", "core_key")
    return config.manually_get_project(project, "loco", "loco_key")


def _request(method, path, api_key, headers=None, **kwargs):
    headers = {"Authorization": f"Loco {api_key}", **(headers or {})}
    response = requests.request(method, _LOCO_API + path, headers=headers, timeout=30, **kwargs)
    exit_if_missing_write_permission(response)
    if not response.ok:
        raise RuntimeError(f"{method} {path} failed: {response.status_code} {response.text}")
    return response


def _locale_plural_forms(api_key):
    return {locale["code"]: locale["plurals"]["forms"] for locale in _request("GET", "/locales", api_key).json()}


def _ask_tags(key, tags):
    print(f"\nCurrent tags of '{key}': {', '.join(tags) or '(none)'}")
    if (input("Keep these tags? [Y/n]: ").lower() or "y") == "y":
        return tags
    return [tag.strip() for tag in input("Input the coma separated tags (ex: android, ios, my kSuite): ").split(",") if tag.strip()]


def _to_xml(elements):
    resources = ET.Element("resources")
    resources.extend(elements)
    return ET.tostring(resources, encoding="UTF-8", xml_declaration=True)


def _abort(message):
    print(message)
    raise SystemExit(1)


def parse_moves(pairs):
    """`old:new` pairs, a lone `old` keeps the same name."""
    moves = [(old, new or old) for old, _, new in (pair.partition(":") for pair in pairs)]
    for keys in (old for old, _ in moves), (new for _, new in moves):
        keys = list(keys)
        if len(set(keys)) != len(keys):
            _abort("The same key can't be used twice")
    return moves


def run(args):
    moves = parse_moves(args.moves)
    source_key, destination_key = _api_key(args.old_project), _api_key(args.new_project)

    for old_key, new_key in moves:
        if not is_key_already_present(old_key, source_key):
            _abort(f"Key '{old_key}' doesn't exist in {args.old_project}")
        if is_key_already_present(new_key, destination_key):
            _abort(f"Key '{new_key}' already exists in {args.new_project}, aborting to avoid overriding assets")

    source_locales, destination_locales = _locale_plural_forms(source_key), _locale_plural_forms(destination_key)
    if source_locales != destination_locales:
        print(f"Warning: {args.old_project} and {args.new_project} don't support the same languages/plurals, aborting")
        for code in sorted(source_locales.keys() | destination_locales.keys()):
            if source_locales.get(code) != destination_locales.get(code):
                print(f"  {code}: {source_locales.get(code)} -> {destination_locales.get(code)}")
        raise SystemExit(1)

    plan = auto.prepare(args, moves) if args.auto else None

    source_tags = {old: _request("GET", f"/assets/{old}.json", source_key).json()["tags"] for old, _ in moves}
    tags = {old: _ask_tags(old, source_tags[old]) for old, _ in moves}

    # Round-trip through Loco's Android XML so plurals and escaping are handled by Loco itself
    exported = {}  # locale -> {new_key: element}
    for locale in source_locales:
        root = ET.fromstring(_request("GET", f"/export/locale/{locale}.xml", source_key, params={"format": "android", "index": "id"}).content)
        exported[locale] = {}
        for old_key, new_key in moves:
            element = root.find(f"*[@name='{old_key}']")
            if element is None:
                print(f"Warning: no {locale} translation for '{old_key}', skipping this locale")
                continue
            element.set("name", new_key)
            exported[locale][new_key] = element

    for old_key, new_key in moves:
        for locale, elements in exported.items():
            if new_key not in elements:
                continue
            params = {"locale": locale, "index": "id"}
            if tags[old_key]:
                params["tag-new"] = ",".join(tags[old_key])
            _request("POST", "/import/xml", destination_key, params=params, data=_to_xml([elements[new_key]]),
                     headers={"Content-Type": "application/xml"})

        if not is_key_already_present(new_key, destination_key):
            _abort(f"Import finished but '{new_key}' can't be found in {args.new_project}, not deleting anything")
        print(f"Moved '{old_key}' ({args.old_project}) to '{new_key}' ({args.new_project})")

    if plan:
        auto.run(plan, args, moves, {locale: _to_xml(elements.values()) for locale, elements in exported.items() if elements})

    old_keys = [old for old, _ in moves]
    ios_keys = [old for old in old_keys if "ios" in source_tags[old]]
    if ios_keys:
        print(f"\nWarning: {', '.join(ios_keys)} tagged ios, make sure iOS doesn't use them anymore before deleting")

    if (input(f"\nDelete {', '.join(old_keys)} from {args.old_project}? [y/N]: ").lower() or "n") != "y":
        return

    for old_key in old_keys:
        plural_ids = [asset["id"] for asset in _request("GET", f"/assets/{old_key}/plurals", source_key).json()]
        for asset_id in [old_key, *plural_ids]:
            response = requests.delete(f"{_LOCO_API}/assets/{asset_id}.json", headers={"Authorization": f"Loco {source_key}"}, timeout=30)
            exit_if_missing_write_permission(response)
            if not response.ok and response.status_code != 404:
                _abort(f"Failed to delete '{asset_id}': {response.status_code} {response.text}")
        print(f"Deleted '{old_key}' from {args.old_project}")
