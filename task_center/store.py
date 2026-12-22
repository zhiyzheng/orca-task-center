"""board.json、userstate.json 与会话缓存的读写（原子写）。"""
import json
import os
import tempfile
from pathlib import Path


def load_json(path, default):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return default


def save_json(path, obj):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=str(path.parent), prefix=path.name + ".", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(obj, f, ensure_ascii=False)
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            os.remove(tmp)


def cache_path(data_dir, env_key, chat_id):
    safe = "".join(c if (c.isalnum() or c in "-_") else "_" for c in chat_id)
    return Path(data_dir) / "cache" / env_key / (safe + ".json")
