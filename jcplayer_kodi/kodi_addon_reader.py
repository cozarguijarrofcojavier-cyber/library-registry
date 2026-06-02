"""
kodi_addon_reader.py — Lógica de lectura de addons e inventario de canales Kodi.

Estrategia por addon:
  - Addons IPTV (naranjito, horus, iptv*):
      1. Busca M3U cacheados en addon_data/<id>/
      2. Busca SQLite con tabla de canales
      3. Busca JSON con lista de canales
      4. Lee settings.xml para encontrar URL fuente y hace fetch
  - Addons AceStream:
      1. Igual que IPTV pero convierte ace:// a HTTP para el engine local
  - Repos y dependencias: excluidos automáticamente
"""

import os
import re
import json
import sqlite3
import xml.etree.ElementTree as ET
import urllib.request
import urllib.error
from typing import List, Dict, Optional

# ── Rutas ──────────────────────────────────────────────────────────────────────

KODI_ADDONS_PATH = os.path.expanduser(r"~\AppData\Roaming\Kodi\addons")
_KODI_USERDATA = os.path.expanduser(r"~\AppData\Roaming\Kodi\userdata")
KODI_ADDON_DATA_PATH = os.path.join(_KODI_USERDATA, "addon_data")

ACESTREAM_BASE_URL = "http://127.0.0.1:6878/ace/getstream?id={}"

# Tipos de addon que ignoramos (no son plugins de vídeo con canales)
_SKIP_TYPES = {"xbmc.addon.repository", "xbmc.addon.skin", "xbmc.addon.service"}

# IDs o palabras clave que nos interesan aunque no declaren "video" en provides
_INTERESTING_KEYWORDS = ("video", "iptv", "naranjito", "horus", "acestream", "tele", "canal")


# ── API pública ────────────────────────────────────────────────────────────────

def get_installed_addons() -> List[Dict]:
    """
    Escanea KODI_ADDONS_PATH y devuelve los addons de vídeo instalados.
    Cada dict: {id, name, version, type, provides, path, error}
    """
    result = []
    if not os.path.isdir(KODI_ADDONS_PATH):
        return result

    for entry in sorted(os.listdir(KODI_ADDONS_PATH)):
        addon_path = os.path.join(KODI_ADDONS_PATH, entry)
        if not os.path.isdir(addon_path):
            continue
        xml_path = os.path.join(addon_path, "addon.xml")
        if not os.path.isfile(xml_path):
            continue
        try:
            info = _parse_addon_xml(xml_path)
            if info:
                result.append(info)
        except Exception as exc:
            result.append({
                "id": entry,
                "name": entry,
                "version": "?",
                "type": "unknown",
                "provides": "",
                "path": addon_path,
                "error": str(exc),
            })

    return result


def get_addon_channels(addon_info: Dict) -> List[Dict]:
    """
    Devuelve la lista de canales para el addon dado.
    Cada canal: {name, url, group, logo, type}
      type ∈ "iptv" | "acestream" | "info" | "error"
    """
    addon_id = addon_info.get("id", "").lower()

    if "acestream" in addon_id:
        return _channels_acestream(addon_info)
    if any(k in addon_id for k in ("naranjito", "horus", "iptv")):
        return _channels_iptv(addon_info)
    return _channels_generic(addon_info)


def acestream_to_http(ace_url: str) -> str:
    """Convierte ace:// o acestream:// a URL HTTP para el engine local."""
    clean = ace_url
    for prefix in ("acestream://", "ace://"):
        clean = clean.replace(prefix, "")
    clean = clean.split("?")[0].split("#")[0].strip()
    return ACESTREAM_BASE_URL.format(clean)


# ── Parseo de addon.xml ────────────────────────────────────────────────────────

def _parse_addon_xml(xml_path: str) -> Optional[Dict]:
    tree = ET.parse(xml_path)
    root = tree.getroot()

    addon_id = root.get("id", "")
    name = root.get("name", addon_id)
    version = root.get("version", "0.0.0")

    # Tipo principal — recorremos TODOS los puntos antes de decidir
    addon_type = ""
    is_repo = False
    for ext in root.findall(".//extension"):
        point = ext.get("point", "")
        if "pluginsource" in point:
            addon_type = "plugin"
        if "repository" in point:
            is_repo = True

    if is_repo and addon_type != "plugin":
        return None  # repositorio puro sin plugin de vídeo

    # Qué provee
    provides_node = root.find(".//provides")
    provides = (provides_node.text or "").strip() if provides_node is not None else ""

    is_video = "video" in provides.lower()
    is_interesting = any(k in addon_id.lower() for k in _INTERESTING_KEYWORDS)

    if not (is_video or is_interesting):
        return None

    return {
        "id": addon_id,
        "name": name,
        "version": version,
        "type": addon_type,
        "provides": provides,
        "path": os.path.dirname(xml_path),
        "error": None,
    }


# ── Estrategias de obtención de canales ───────────────────────────────────────

def _channels_iptv(addon_info: Dict) -> List[Dict]:
    addon_id = addon_info["id"]
    data_dir = os.path.join(KODI_ADDON_DATA_PATH, addon_id)
    channels: List[Dict] = []

    # 1. M3U cacheados
    for path in _find_files(data_dir, (".m3u", ".m3u8")):
        channels.extend(_parse_m3u_file(path))

    # 2. SQLite
    if not channels:
        for path in _find_files(data_dir, (".db",)):
            channels.extend(_read_sqlite_channels(path))

    # 3. JSON
    if not channels:
        for path in _find_files(data_dir, (".json",)):
            channels.extend(_read_json_channels(path))

    # 4. Fetch desde URL en settings
    if not channels:
        url = _source_url_from_settings(addon_id)
        if url:
            try:
                channels = _fetch_m3u(url)
            except urllib.error.URLError as exc:
                channels = [_error_channel(f"No se pudo descargar la lista: {exc.reason}")]
            except Exception as exc:
                channels = [_error_channel(f"Error al obtener canales: {exc}")]

    if not channels:
        channels = [_info_channel(
            "No se encontraron canales. "
            "Ejecuta el addon en Kodi para que genere la caché local."
        )]

    return channels


def _channels_acestream(addon_info: Dict) -> List[Dict]:
    addon_id = addon_info["id"]
    data_dir = os.path.join(KODI_ADDON_DATA_PATH, addon_id)
    channels: List[Dict] = []

    for path in _find_files(data_dir, (".json",)):
        channels.extend(_read_acestream_json(path))

    if not channels:
        for path in _find_files(data_dir, (".m3u", ".m3u8")):
            channels.extend(_parse_m3u_acestream(path))

    if not channels:
        for path in _find_files(data_dir, (".db",)):
            channels.extend(_read_sqlite_channels(path))

    if not channels:
        channels = [_info_channel(
            "No se encontraron canales AceStream. "
            "Asegúrate de haber abierto el addon en Kodi al menos una vez."
        )]

    return channels


def _channels_generic(addon_info: Dict) -> List[Dict]:
    addon_id = addon_info["id"]
    data_dir = os.path.join(KODI_ADDON_DATA_PATH, addon_id)
    channels: List[Dict] = []

    for path in _find_files(data_dir, (".m3u", ".m3u8")):
        channels.extend(_parse_m3u_file(path))
    if not channels:
        for path in _find_files(data_dir, (".db",)):
            channels.extend(_read_sqlite_channels(path))
    if not channels:
        for path in _find_files(data_dir, (".json",)):
            channels.extend(_read_json_channels(path))
    if not channels:
        url = _source_url_from_settings(addon_id)
        if url:
            try:
                channels = _fetch_m3u(url)
            except Exception as exc:
                channels = [_error_channel(str(exc))]

    if not channels:
        channels = [_info_channel("No se encontró contenido para este addon.")]

    return channels


# ── Helpers de lectura ─────────────────────────────────────────────────────────

def _find_files(directory: str, extensions: tuple) -> List[str]:
    found = []
    if not os.path.isdir(directory):
        return found
    for root, _, files in os.walk(directory):
        for fname in files:
            if fname.lower().endswith(extensions):
                found.append(os.path.join(root, fname))
    return found


def _parse_m3u_file(filepath: str) -> List[Dict]:
    try:
        with open(filepath, "r", encoding="utf-8", errors="replace") as fh:
            return _parse_m3u_text(fh.read())
    except OSError as exc:
        return [_error_channel(f"No se pudo leer {os.path.basename(filepath)}: {exc}")]


def _parse_m3u_acestream(filepath: str) -> List[Dict]:
    channels = _parse_m3u_file(filepath)
    for ch in channels:
        url = ch.get("url", "")
        if "ace://" in url or "acestream://" in url:
            ch["url"] = acestream_to_http(url)
            ch["type"] = "acestream"
    return channels


def _parse_m3u_text(content: str) -> List[Dict]:
    channels: List[Dict] = []
    name = logo = group = None

    for line in content.splitlines():
        line = line.strip()
        if not line:
            continue

        if line.startswith("#EXTINF"):
            m = re.search(r',(.+)$', line)
            name = m.group(1).strip() if m else "Canal"
            m = re.search(r'tvg-logo="([^"]*)"', line)
            logo = m.group(1) if m else ""
            m = re.search(r'group-title="([^"]*)"', line)
            group = m.group(1) if m else ""

        elif not line.startswith("#"):
            if name is None:
                name = line

            url = line
            ch_type = "acestream" if ("ace://" in url or "acestream://" in url) else "iptv"

            if ch_type == "acestream":
                url = acestream_to_http(url)

            channels.append({
                "name": name,
                "url": url,
                "logo": logo or "",
                "group": group or "",
                "type": ch_type,
            })
            name = logo = group = None

    return channels


def _fetch_m3u(url: str) -> List[Dict]:
    req = urllib.request.Request(url, headers={"User-Agent": "JCPlayer/5.1 (Kodi-tab)"})
    with urllib.request.urlopen(req, timeout=15) as resp:
        content = resp.read().decode("utf-8", errors="replace")
    return _parse_m3u_text(content)


def _source_url_from_settings(addon_id: str) -> Optional[str]:
    settings_path = os.path.join(KODI_ADDON_DATA_PATH, addon_id, "settings.xml")
    if not os.path.isfile(settings_path):
        return None
    try:
        tree = ET.parse(settings_path)
        root = tree.getroot()
        for setting in root.findall(".//setting"):
            sid = (setting.get("id") or "").lower()
            val = setting.get("value") or (setting.text or "")
            val = val.strip()
            if any(k in sid for k in ("m3u", "url", "source", "playlist", "lista", "link")):
                if val.startswith(("http://", "https://", "ftp://")):
                    return val
    except Exception:
        pass
    return None


def _read_sqlite_channels(filepath: str) -> List[Dict]:
    channels: List[Dict] = []
    try:
        conn = sqlite3.connect(f"file:{filepath}?mode=ro", uri=True)
        cur = conn.cursor()
        cur.execute("SELECT name FROM sqlite_master WHERE type='table'")
        tables = [row[0] for row in cur.fetchall()]

        for table in tables:
            if not any(k in table.lower() for k in ("channel", "stream", "item", "media", "video", "entry")):
                continue
            try:
                cur.execute(f"PRAGMA table_info({table})")
                cols = [row[1] for row in cur.fetchall()]
                name_col = next(
                    (c for c in cols if any(k in c.lower() for k in ("name", "title", "nombre", "label"))),
                    None
                )
                url_col = next(
                    (c for c in cols if any(k in c.lower() for k in ("url", "stream", "path", "link", "src"))),
                    None
                )
                if not (name_col and url_col):
                    continue
                cur.execute(f"SELECT {name_col}, {url_col} FROM \"{table}\" LIMIT 1000")
                for row in cur.fetchall():
                    name, url = str(row[0] or ""), str(row[1] or "")
                    if not (name and url):
                        continue
                    ch_type = "acestream" if ("ace://" in url or "acestream://" in url) else "iptv"
                    if ch_type == "acestream":
                        url = acestream_to_http(url)
                    channels.append({"name": name, "url": url, "group": "", "logo": "", "type": ch_type})
            except Exception:
                continue
        conn.close()
    except Exception:
        pass
    return channels


def _read_json_channels(filepath: str) -> List[Dict]:
    channels: List[Dict] = []
    try:
        with open(filepath, "r", encoding="utf-8", errors="replace") as fh:
            data = json.load(fh)
        items = data if isinstance(data, list) else next(
            (data[k] for k in ("channels", "items", "data", "list", "canales") if k in data and isinstance(data[k], list)),
            []
        )
        for item in items[:2000]:
            if not isinstance(item, dict):
                continue
            name = item.get("name") or item.get("title") or item.get("nombre") or item.get("label")
            url = item.get("url") or item.get("stream") or item.get("link") or item.get("path") or item.get("src")
            if not (name and url):
                continue
            name, url = str(name), str(url)
            ch_type = "acestream" if ("ace://" in url or "acestream://" in url) else "iptv"
            if ch_type == "acestream":
                url = acestream_to_http(url)
            channels.append({
                "name": name, "url": url,
                "group": str(item.get("group", item.get("grupo", item.get("category", "")))),
                "logo": str(item.get("logo", item.get("icon", item.get("thumbnail", "")))),
                "type": ch_type,
            })
    except Exception:
        pass
    return channels


def _read_acestream_json(filepath: str) -> List[Dict]:
    """Como _read_json_channels pero también convierte IDs raw de acestream."""
    channels = _read_json_channels(filepath)
    result = []
    for ch in channels:
        url = ch.get("url", "")
        if url and not url.startswith("http") and re.fullmatch(r"[0-9a-fA-F]{40}", url.strip()):
            ch["url"] = ACESTREAM_BASE_URL.format(url.strip())
            ch["type"] = "acestream"
        result.append(ch)
    return result


# ── Canales de sistema ─────────────────────────────────────────────────────────

def _info_channel(msg: str) -> Dict:
    return {"name": msg, "url": "", "group": "", "logo": "", "type": "info"}


def _error_channel(msg: str) -> Dict:
    return {"name": f"⚠ {msg}", "url": "", "group": "", "logo": "", "type": "error"}
