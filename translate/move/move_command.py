"""`ink locomove`: copy a key between two Loco projects, then optionally delete the source key."""
import xml.etree.ElementTree as ET

import requests

import config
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


def _ask_tags(tags):
    print(f"Current tags: {', '.join(tags) or '(none)'}")
    if (input("Keep these tags? [Y/n]: ").lower() or "y") == "y":
        return tags
    return [tag.strip() for tag in input("Input the coma separated tags (ex: android, ios, my kSuite): ").split(",") if tag.strip()]


def run(args):
    source_key, destination_key = _api_key(args.old_project), _api_key(args.new_project)

    if not is_key_already_present(args.old_key, source_key):
        print(f"Key '{args.old_key}' doesn't exist in {args.old_project}")
        raise SystemExit(1)
    if is_key_already_present(args.new_key, destination_key):
        print(f"Key '{args.new_key}' already exists in {args.new_project}, aborting to avoid overriding assets")
        raise SystemExit(1)

    source_locales, destination_locales = _locale_plural_forms(source_key), _locale_plural_forms(destination_key)
    if source_locales != destination_locales:
        print(f"Warning: {args.old_project} and {args.new_project} don't support the same languages/plurals, aborting")
        for code in sorted(source_locales.keys() | destination_locales.keys()):
            if source_locales.get(code) != destination_locales.get(code):
                print(f"  {code}: {source_locales.get(code)} -> {destination_locales.get(code)}")
        raise SystemExit(1)

    tags = _ask_tags(_request("GET", f"/assets/{args.old_key}.json", source_key).json()["tags"])

    # Round-trip through Loco's Android XML so plurals and escaping are handled by Loco itself
    exported = {}
    for locale in source_locales:
        xml = _request("GET", f"/export/locale/{locale}.xml", source_key, params={"format": "android", "index": "id"}).content
        element = ET.fromstring(xml).find(f"*[@name='{args.old_key}']")
        if element is None:
            print(f"Warning: no {locale} translation for '{args.old_key}', skipping this locale")
            continue
        element.set("name", args.new_key)
        resources = ET.Element("resources")
        resources.append(element)
        exported[locale] = ET.tostring(resources, encoding="UTF-8", xml_declaration=True)

    for locale, xml in exported.items():
        params = {"locale": locale, "index": "id"}
        if tags:
            params["tag-new"] = ",".join(tags)
        _request("POST", "/import/xml", destination_key, params=params, data=xml, headers={"Content-Type": "application/xml"})

    if not is_key_already_present(args.new_key, destination_key):
        print(f"Import finished but '{args.new_key}' can't be found in {args.new_project}, not deleting anything")
        raise SystemExit(1)
    print(f"\nMoved '{args.old_key}' ({args.old_project}) to '{args.new_key}' ({args.new_project}) for {len(exported)} locales")

    if (input(f"Delete '{args.old_key}' from {args.old_project}? [y/N]: ").lower() or "n") != "y":
        return

    plural_ids = [asset["id"] for asset in _request("GET", f"/assets/{args.old_key}/plurals", source_key).json()]
    for asset_id in [args.old_key, *plural_ids]:
        response = requests.delete(f"{_LOCO_API}/assets/{asset_id}.json", headers={"Authorization": f"Loco {source_key}"}, timeout=30)
        exit_if_missing_write_permission(response)
        if not response.ok and response.status_code != 404:
            print(f"Failed to delete '{asset_id}': {response.status_code} {response.text}")
            raise SystemExit(1)
    print(f"Deleted '{args.old_key}' from {args.old_project}")
