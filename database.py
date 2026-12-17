import copy
import json
import os
import threading
import time

DB_FILE = "database.json"
_db_lock = threading.Lock()
_db_cache = None
_db_cache_mtime = None

def _load_db_unlocked():
    global _db_cache, _db_cache_mtime
    if not os.path.exists(DB_FILE):
        _db_cache = {"authorized_users": {}}
        _db_cache_mtime = None
        return copy.deepcopy(_db_cache)
    try:
        mtime = os.path.getmtime(DB_FILE)
        if _db_cache is not None and _db_cache_mtime == mtime:
            return copy.deepcopy(_db_cache)
        with open(DB_FILE, "r", encoding="utf-8") as f:
            _db_cache = json.load(f)
            _db_cache_mtime = mtime
            return copy.deepcopy(_db_cache)
    except Exception:
        return {"authorized_users": {}}

def load_db():
    with _db_lock:
        return _load_db_unlocked()

def _save_db_unlocked(data):
    global _db_cache, _db_cache_mtime
    tmp_file = DB_FILE + ".tmp"
    with open(tmp_file, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2, ensure_ascii=False)
    os.replace(tmp_file, DB_FILE)
    _db_cache = copy.deepcopy(data)
    try:
        _db_cache_mtime = os.path.getmtime(DB_FILE)
    except Exception:
        _db_cache_mtime = None

def save_db(data):
    with _db_lock:
        _save_db_unlocked(data)

def get_credits(user_id: str) -> int:
    db = load_db()
    return db.get("authorized_users", {}).get(user_id, 0)

def add_authorization(user_id: str, count: int = 2):
    with _db_lock:
        db = _load_db_unlocked()
        if "authorized_users" not in db:
            db["authorized_users"] = {}
        db["authorized_users"][user_id] = count
        _save_db_unlocked(db)
        return count

def try_reserve_credit(user_ids: list) -> str | None:
    with _db_lock:
        db = _load_db_unlocked()
        users = db.get("authorized_users", {})
        for uid in user_ids:
            if uid and users.get(uid, 0) > 0:
                users[uid] -= 1
                db["authorized_users"] = users
                _save_db_unlocked(db)
                return uid
        return None

def refund_credit(user_id: str):
    if not user_id:
        return
    with _db_lock:
        db = _load_db_unlocked()
        users = db.get("authorized_users", {})
        users[user_id] = users.get(user_id, 0) + 1
        db["authorized_users"] = users
        _save_db_unlocked(db)

def try_reserve_trial(user_ids: list) -> bool:
    with _db_lock:
        db = _load_db_unlocked()
        used = db.get("trial_used", [])
        used_set = set(used)
        if any(u in used_set for u in user_ids if u):
            return False
        changed = False
        for u in user_ids:
            if u and u not in used:
                used.append(u)
                changed = True
        if changed:
            db["trial_used"] = used
            _save_db_unlocked(db)
        return changed

def refund_trial(user_ids: list):
    valid_set = {u for u in user_ids if u}
    if not valid_set:
        return
    with _db_lock:
        db = _load_db_unlocked()
        used = db.get("trial_used", [])
        nova = [u for u in used if u not in valid_set]
        if len(nova) != len(used):
            db["trial_used"] = nova
            _save_db_unlocked(db)

def remove_authorization(user_id: str):
    with _db_lock:
        db = _load_db_unlocked()
        if user_id in db.get("authorized_users", {}):
            del db["authorized_users"][user_id]
            _save_db_unlocked(db)
            return True
        return False

def list_authorized() -> dict:
    db = load_db()
    users = db.get("authorized_users", {})
    return {u: c for u, c in users.items() if c > 0}

def block_user(user_id: str):
    with _db_lock:
        db = _load_db_unlocked()
        blocked = db.get("blocked_users", [])
        if user_id not in blocked:
            blocked.append(user_id)
            db["blocked_users"] = blocked
            _save_db_unlocked(db)

def unblock_user(user_id: str) -> bool:
    with _db_lock:
        db = _load_db_unlocked()
        blocked = db.get("blocked_users", [])
        if user_id in blocked:
            blocked.remove(user_id)
            db["blocked_users"] = blocked
            _save_db_unlocked(db)
            return True
        return False

def list_blocked() -> list:
    db = load_db()
    return db.get("blocked_users", [])

def get_antidelete_config() -> tuple[bool, set]:
    db = load_db()
    is_global = bool(db.get("antidelete_global", False))
    groups = set(db.get("antidelete_groups", []))
    return is_global, groups

def save_antidelete_config(is_global: bool, groups: set):
    with _db_lock:
        db = _load_db_unlocked()
        db["antidelete_global"] = bool(is_global)
        db["antidelete_groups"] = sorted(list(groups))
        _save_db_unlocked(db)

def is_sudo(user_ids: list) -> bool:
    db = load_db()
    sudo_list = set(db.get("sudo_users", []))
    return any(u in sudo_list for u in user_ids if u)

def add_sudo(user_id: str):
    with _db_lock:
        db = _load_db_unlocked()
        sudo_list = db.get("sudo_users", [])
        if user_id and user_id not in sudo_list:
            sudo_list.append(user_id)
            db["sudo_users"] = sudo_list
            _save_db_unlocked(db)

def remove_sudo(user_id: str) -> bool:
    with _db_lock:
        db = _load_db_unlocked()
        sudo_list = db.get("sudo_users", [])
        if user_id in sudo_list:
            sudo_list.remove(user_id)
            db["sudo_users"] = sudo_list
            _save_db_unlocked(db)
            return True
        return False

def is_silenced(user_ids: list) -> bool:
    db = load_db()
    silenced_list = set(db.get("silenced_users", []))
    return any(u in silenced_list for u in user_ids if u)

def add_silenced(user_id: str):
    with _db_lock:
        db = _load_db_unlocked()
        silenced_list = db.get("silenced_users", [])
        if user_id and user_id not in silenced_list:
            silenced_list.append(user_id)
            db["silenced_users"] = silenced_list
            _save_db_unlocked(db)

def remove_silenced(user_id: str) -> bool:
    with _db_lock:
        db = _load_db_unlocked()
        silenced_list = db.get("silenced_users", [])
        if user_id in silenced_list:
            silenced_list.remove(user_id)
            db["silenced_users"] = silenced_list
            _save_db_unlocked(db)
            return True
        return False

def list_silenced() -> list:
    db = load_db()
    return db.get("silenced_users", [])

def get_ia_chats() -> dict:
    db = load_db()
    chats = db.get("ia_chats", {})
    if not isinstance(chats, dict):
        return {}
    normalizado = {}
    for cid, val in chats.items():
        if isinstance(val, dict):
            normalizado[cid] = {
                "instruction": val.get("instruction", ""),
                "target": val.get("target", ""),
                "aliases": [str(a) for a in val.get("aliases", []) if a] if isinstance(val.get("aliases"), list) else [],
            }
        else:
            normalizado[cid] = {"instruction": str(val or ""), "target": "", "aliases": []}
    return normalizado

def set_ia_chat(chat_id: str, instruction: str = "", target: str = "", aliases: list = None):
    with _db_lock:
        db = _load_db_unlocked()
        chats = db.get("ia_chats", {})
        if not isinstance(chats, dict):
            chats = {}
        entry = {"instruction": instruction, "target": target}
        if aliases:
            entry["aliases"] = [str(a) for a in aliases if a]
        chats[chat_id] = entry
        db["ia_chats"] = chats
        _save_db_unlocked(db)

def remove_ia_chat(chat_id: str) -> bool:
    with _db_lock:
        db = _load_db_unlocked()
        chats = db.get("ia_chats", {})
        if isinstance(chats, dict) and chat_id in chats:
            del chats[chat_id]
            db["ia_chats"] = chats
            _save_db_unlocked(db)
            return True
        return False

def get_ia_personality() -> str:
    db = load_db()
    return (db.get("ia_personality") or "").strip()

def set_ia_personality(personality: str):
    with _db_lock:
        db = _load_db_unlocked()
        db["ia_personality"] = (personality or "").strip()
        _save_db_unlocked(db)

def get_ia_preset() -> str:
    db = load_db()
    return (db.get("ia_preset") or "").strip()

def set_ia_preset(preset: str):
    with _db_lock:
        db = _load_db_unlocked()
        db["ia_preset"] = (preset or "").strip()
        _save_db_unlocked(db)

def get_ia_allowed_groups() -> set:
    db = load_db()
    return set(db.get("ia_allowed_groups", []))

def set_ia_allowed_group(chat_id: str, allowed: bool):
    with _db_lock:
        db = _load_db_unlocked()
        groups = set(db.get("ia_allowed_groups", []))
        if allowed:
            groups.add(chat_id)
        else:
            groups.discard(chat_id)
        db["ia_allowed_groups"] = sorted(list(groups))
        _save_db_unlocked(db)

def is_bot_paused() -> bool:
    db = load_db()
    return bool(db.get("bot_paused", False))

def set_bot_paused(paused: bool):
    with _db_lock:
        db = _load_db_unlocked()
        db["bot_paused"] = bool(paused)
        _save_db_unlocked(db)

def get_antilink_groups() -> set:
    db = load_db()
    return set(db.get("antilink_groups", []))

def set_antilink_group(chat_id: str, enabled: bool):
    with _db_lock:
        db = _load_db_unlocked()
        groups = set(db.get("antilink_groups", []))
        if enabled:
            groups.add(chat_id)
        else:
            groups.discard(chat_id)
        db["antilink_groups"] = sorted(list(groups))
        _save_db_unlocked(db)

def try_claim_bonus(user_ids: list, credits: int = 2) -> bool:
    valid_ids = [u for u in user_ids if u]
    if not valid_ids:
        return False
    with _db_lock:
        db = _load_db_unlocked()
        used = db.get("bonus_used", [])
        used_set = set(used) | set(db.get("mendingo_used", []))
        if any(u in used_set for u in valid_ids):
            return False
        for u in valid_ids:
            if u not in used:
                used.append(u)
        db["bonus_used"] = used
        users = db.get("authorized_users", {})
        primary = valid_ids[0]
        users[primary] = users.get(primary, 0) + credits
        db["authorized_users"] = users
        _save_db_unlocked(db)
        return True

def get_tts_voice() -> str:
    db = load_db()
    return (db.get("tts_voice") or "francisca").strip().lower()

def set_tts_voice(voice: str):
    with _db_lock:
        db = _load_db_unlocked()
        db["tts_voice"] = (voice or "francisca").strip().lower()
        _save_db_unlocked(db)

def get_owner_style_samples() -> list:
    db = load_db()
    samples = db.get("owner_style_samples", [])
    return [str(s) for s in samples if s] if isinstance(samples, list) else []

def add_owner_style_sample(text: str, max_samples: int = 60):
    limpo = " ".join((text or "").split()).strip()
    if len(limpo) < 4 or len(limpo) > 180:
        return
    with _db_lock:
        db = _load_db_unlocked()
        samples = db.get("owner_style_samples", [])
        if not isinstance(samples, list):
            samples = []
        if limpo in samples:
            samples.remove(limpo)
        samples.append(limpo)
        db["owner_style_samples"] = samples[-max_samples:]
        _save_db_unlocked(db)

def clear_owner_style_samples():
    with _db_lock:
        db = _load_db_unlocked()
        db["owner_style_samples"] = []
        _save_db_unlocked(db)

def get_owner_recent_chats() -> dict:
    db = load_db()
    recs = db.get("owner_recent_chats", {})
    return recs if isinstance(recs, dict) else {}

def record_owner_recent_chat(chat_id: str, name: str, is_group: bool, max_items: int = 40):
    if not chat_id:
        return
    agora = time.time()
    with _db_lock:
        db = _load_db_unlocked()
        recs = db.get("owner_recent_chats", {})
        if not isinstance(recs, dict):
            recs = {}
        cur = recs.get(chat_id, {})
        if not isinstance(cur, dict):
            cur = {}
        novo_nome = (name or cur.get("name") or chat_id)[:80]
        if (agora - float(cur.get("last_at", 0))) < 60 and cur.get("name") == novo_nome:
            return
        recs[chat_id] = {
            "name": novo_nome,
            "is_group": bool(is_group),
            "last_at": agora,
        }
        if len(recs) > max_items:
            ordenados = sorted(recs.items(), key=lambda kv: kv[1].get("last_at", 0), reverse=True)[:max_items]
            recs = dict(ordenados)
        db["owner_recent_chats"] = recs
        _save_db_unlocked(db)
