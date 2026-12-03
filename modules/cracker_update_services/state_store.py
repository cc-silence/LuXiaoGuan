"""Persistent per-app notified release tag tracking."""
from modules.config_services.config_store import application_settings_pair, user_config_dir


def _store():
    from modules.config_manager import CONFIG_DIR
    return application_settings_pair(
        user_config_dir() / "cracker_updates.json",
        CONFIG_DIR / "cracker_updates.json",
    )


def load_notified_tags(store=None) -> dict[str, str]:
    """Return mapping of app_key -> last notified release tag."""
    target = store or _store()
    data = target.read_newest_json()
    if not isinstance(data, dict):
        return {}
    raw = data.get("notified_tags", {})
    if not isinstance(raw, dict):
        return {}
    return {str(k): str(v) for k, v in raw.items() if k and v}


def mark_tags_notified(tags_by_key: dict[str, str], store=None) -> None:
    """Persist notified release tags so the same release is not notified again."""
    if not tags_by_key:
        return
    target = store or _store()
    current = load_notified_tags(target)
    changed = False
    for key, tag in tags_by_key.items():
        clean_tag = str(tag or "").strip()
        if key and clean_tag and current.get(key) != clean_tag:
            current[key] = clean_tag
            changed = True
    if changed:
        target.write_json({"notified_tags": current})


def is_tag_notified(app_key: str, tag: str, store=None) -> bool:
    clean_tag = str(tag or "").strip()
    if not clean_tag:
        return True
    return load_notified_tags(store).get(app_key) == clean_tag
