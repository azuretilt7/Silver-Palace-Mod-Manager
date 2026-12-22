"""
Silver Palace Mod Manager
-------------------------
Local mod manager for Silver Palace: browses GameBanana, downloads mods,
unpacks them and puts them where the game loads them. Python 3.9+.

The UI runs in its own window when pywebview is installed (always in the .exe);
without it, everything still works in an Edge/Chrome window, stdlib only.

Run:  python app.py           (opens the UI in an app window)
      python app.py --no-ui   (server only)
"""
import json
import os
import re
import shutil
import string
import subprocess
import sys
import threading
import time
import traceback
import urllib.error
import urllib.parse
import urllib.request
import uuid
import webbrowser
import zipfile
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

FROZEN = getattr(sys, "frozen", False)  # built into an .exe with PyInstaller
APP_DIR = Path(sys.executable).resolve().parent if FROZEN else Path(__file__).resolve().parent
RES_DIR = Path(getattr(sys, "_MEIPASS", APP_DIR))  # bundled read-only resources (ui/)
DATA_DIR = Path(os.environ.get("SPMM_DATA") or (APP_DIR / "data"))
LIB_DIR = DATA_DIR / "library"
TMP_DIR = DATA_DIR / "tmp"
CACHE_DIR = DATA_DIR / "cache"
CONFIG_FILE = DATA_DIR / "config.json"
STATE_FILE = DATA_DIR / "mods.json"
UI_DIR = RES_DIR / "ui"
UI_FILE = UI_DIR / "index.html"
STATIC = {"/icon.png": "image/png", "/icon.ico": "image/x-icon"}

APP_VERSION = "1.3.0"
PORT = int(os.environ.get("SPMM_PORT", "47821"))
GB_GAME_ID = 24145
GB_SKINS_CAT = 52707
GB_API = "https://gamebanana.com/apiv11"
UA = "SilverPalaceModManager/1.0"
GAME_EXE = "SilverPalaceClient-Win64-Shipping.exe"

PAK_EXT = {".pak", ".ucas", ".utoc", ".sig"}
PLUGIN_EXT = {".asi", ".dll"}
XXMI_EXT = {".ib", ".buf", ".vb"}
UPLUGIN_NAME = "SpLocalContent.uplugin"
# Written only when no mod archive ships its own SpLocalContent.uplugin.
DEFAULT_UPLUGIN = {
    "FileVersion": 3,
    "Version": 1,
    "VersionName": "1.0",
    "FriendlyName": "SpLocalContent",
    "Description": "Local content mounted by Silver Palace Mod Manager",
    "Category": "Other",
    "CanContainContent": True,
    "IsBetaVersion": False,
    "IsExperimentalVersion": False,
    "Installed": False,
    "EnabledByDefault": True,
}

# Fallback if GameBanana is unreachable. id -> name (GameBanana Skins sub-categories)
FALLBACK_CHARS = {
    52708: "Alf", 52709: "Argos", 52710: "Bentham", 52711: "Captain Kaboom",
    52712: "Cinderella", 52713: "Cordelia", 52714: "Cynthia II", 52715: "Feys",
    52716: "Firtho", 52717: "Gratia", 52718: "Grimm", 52719: "Gucia", 52720: "Hugin",
    52721: "Lorin", 52722: "Morgane", 52723: "Munin", 52724: "Red Rose", 52725: "Rex",
    52726: "Skink", 52727: "Susan", 52728: "Tinsley",
}
# Internal asset names used in pak file names -> character (for local imports)
INTERNAL_NAMES = {"ashley": "Cinderella"}

LOCK = threading.RLock()
JOBS = {}


# ----------------------------------------------------------------- storage --
def load_json(path, default):
    try:
        return json.loads(Path(path).read_text("utf-8"))
    except Exception:
        return default


def save_json(path, data):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), "utf-8")
    os.replace(tmp, path)


DEFAULT_CONFIG = {
    "game_path": "",
    "target": "splocal",       # splocal: Mods\SpLocalContent\...  | tilde: Content\Paks\~mods
    "xxmi_mods_path": "",
    "nsfw": "show",            # show | hide
    "single_per_slot": True,
    "auto_activate": True,
    "allow_plugins": True,
}


def get_config():
    cfg = dict(DEFAULT_CONFIG)
    cfg.update(load_json(CONFIG_FILE, {}))
    if cfg.get("nsfw") not in ("show", "hide"):
        cfg["nsfw"] = "show"
    return cfg


def set_config(**kw):
    with LOCK:
        cfg = get_config()
        cfg.update({k: v for k, v in kw.items() if k in DEFAULT_CONFIG})
        save_json(CONFIG_FILE, cfg)
        return cfg


def get_mods():
    return load_json(STATE_FILE, {})


def save_mods(mods):
    save_json(STATE_FILE, mods)


# ---------------------------------------------------------- game discovery --
def is_game_dir(p):
    p = Path(p)
    return (p / "Content" / "Paks").is_dir() and (p / "Binaries" / "Win64").is_dir()


def normalize_game_dir(p):
    """Accept the launcher dir, 'Silver Palace' dir or the inner SilverPalace dir."""
    p = Path(p)
    for c in (p, p / "SilverPalace", p / "Silver Palace" / "SilverPalace"):
        if is_game_dir(c):
            return str(c)
    return None


def registry_candidates():
    out = []
    try:
        import winreg
        roots = [(winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall"),
                 (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\WOW6432Node\Microsoft\Windows\CurrentVersion\Uninstall"),
                 (winreg.HKEY_CURRENT_USER, r"SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall")]
        for root, key in roots:
            try:
                k = winreg.OpenKey(root, key)
            except OSError:
                continue
            for i in range(winreg.QueryInfoKey(k)[0]):
                try:
                    sk = winreg.OpenKey(k, winreg.EnumKey(k, i))
                    name = winreg.QueryValueEx(sk, "DisplayName")[0]
                    if "silver palace" in str(name).lower():
                        for v in ("InstallLocation", "InstallPath", "DisplayIcon", "UninstallString"):
                            try:
                                val = str(winreg.QueryValueEx(sk, v)[0]).strip('"')
                                out.append(val if os.path.isdir(val) else os.path.dirname(val))
                            except OSError:
                                pass
                except OSError:
                    pass
    except ImportError:
        pass
    return out


def steam_libraries():
    libs = []
    for base in (r"C:\Program Files (x86)\Steam", r"C:\Program Files\Steam"):
        vdf = Path(base) / "steamapps" / "libraryfolders.vdf"
        if vdf.exists():
            libs.append(base)
            libs += [m.replace("\\\\", "\\") for m in re.findall(r'"path"\s+"([^"]+)"', vdf.read_text("utf-8", "ignore"))]
    return libs


def detect_game():
    cands = registry_candidates()
    drives = [f"{d}:\\" for d in string.ascii_uppercase if os.path.exists(f"{d}:\\")]
    for d in drives:
        for sub in ("Program Files", "Program Files (x86)", "", "Games", "Game", "Games\\Launchers"):
            cands.append(os.path.join(d, sub, "SilverPalaceLauncherGlobal"))
            cands.append(os.path.join(d, sub, "Silver Palace"))
    for lib in steam_libraries():
        cands.append(os.path.join(lib, "steamapps", "common", "Silver Palace"))
    for c in cands:
        try:
            r = normalize_game_dir(c)
        except OSError:
            r = None
        if r:
            return r
    return None


def game_dir():
    cfg = get_config()
    gp = cfg.get("game_path")
    if gp and is_game_dir(gp):
        return Path(gp)
    found = detect_game()
    if found:
        set_config(game_path=found)
        return Path(found)
    return None


def pak_target(gd, cfg=None):
    cfg = cfg or get_config()
    if cfg.get("target") == "tilde":
        return gd / "Content" / "Paks" / "~mods"
    return gd / "Mods" / "SpLocalContent" / "Content" / "Paks" / "WindowsClient"


def game_running():
    try:
        out = subprocess.run(["tasklist", "/FI", f"IMAGENAME eq {GAME_EXE}", "/NH"],
                             capture_output=True, text=True, creationflags=0x08000000).stdout
        return GAME_EXE.lower() in out.lower()
    except Exception:
        return False


def dir_writable(p):
    p = Path(p)
    while not p.exists():
        p = p.parent
    probe = p / f".spmm_probe_{uuid.uuid4().hex}"
    try:
        probe.write_text("x")
        probe.unlink()
        return True
    except OSError:
        return False


# ------------------------------------------------------- file ops (+ UAC) --
def run_ops(ops):
    """ops: list of [op, a, b]. Runs directly; if access is denied, runs the
    whole batch once in an elevated helper process (one UAC prompt)."""
    try:
        _apply_ops(ops)
        return
    except PermissionError:
        pass
    job = TMP_DIR / f"elevated_{uuid.uuid4().hex}.json"
    res = job.with_suffix(".result")
    save_json(job, ops)
    run_elevated_and_wait(["--elevated-job", str(job)])
    result = load_json(res, None)
    for f in (job, res):
        try:
            f.unlink()
        except OSError:
            pass
    if not result or not result.get("ok"):
        raise RuntimeError("No write access to the game folder (UAC prompt declined or failed): "
                           + (result or {}).get("error", "no response"))


def run_elevated_and_wait(args, verb="runas"):
    """Start this program again as administrator (standard Windows UAC prompt)
    via ShellExecuteEx 'runas', and wait for it to finish."""
    import ctypes
    from ctypes import wintypes

    class SHELLEXECUTEINFOW(ctypes.Structure):
        _fields_ = [("cbSize", wintypes.DWORD), ("fMask", ctypes.c_ulong), ("hwnd", wintypes.HWND),
                    ("lpVerb", wintypes.LPCWSTR), ("lpFile", wintypes.LPCWSTR),
                    ("lpParameters", wintypes.LPCWSTR), ("lpDirectory", wintypes.LPCWSTR),
                    ("nShow", ctypes.c_int), ("hInstApp", wintypes.HINSTANCE), ("lpIDList", ctypes.c_void_p),
                    ("lpClass", wintypes.LPCWSTR), ("hkeyClass", wintypes.HKEY), ("dwHotKey", wintypes.DWORD),
                    ("hIcon", wintypes.HANDLE), ("hProcess", wintypes.HANDLE)]

    exe = sys.executable
    if not FROZEN:
        args = [str(Path(__file__).resolve())] + list(args)
        w = Path(exe).with_name("pythonw.exe")  # no console window for the helper
        if w.exists():
            exe = str(w)
    params = subprocess.list2cmdline(args)
    info = SHELLEXECUTEINFOW(cbSize=ctypes.sizeof(SHELLEXECUTEINFOW), fMask=0x00000040,  # NOCLOSEPROCESS
                             lpVerb=verb, lpFile=exe, lpParameters=params, nShow=0)
    if not ctypes.windll.shell32.ShellExecuteExW(ctypes.byref(info)):
        return  # user declined UAC
    ctypes.windll.kernel32.WaitForSingleObject(info.hProcess, 0xFFFFFFFF)
    ctypes.windll.kernel32.CloseHandle(info.hProcess)


def _apply_ops(ops):
    for op in ops:
        kind = op[0]
        if kind == "mkdir":
            Path(op[1]).mkdir(parents=True, exist_ok=True)
        elif kind == "copy":
            Path(op[2]).parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(op[1], op[2])
        elif kind == "write":
            Path(op[1]).parent.mkdir(parents=True, exist_ok=True)
            Path(op[1]).write_text(op[2], "utf-8")
        elif kind == "move":
            Path(op[2]).parent.mkdir(parents=True, exist_ok=True)
            shutil.move(op[1], op[2])
        elif kind == "delete":
            p = Path(op[1])
            if p.is_file():
                p.unlink()
            elif p.is_dir():
                shutil.rmtree(p)
        elif kind == "rmdir_empty":
            p = Path(op[1])
            try:
                if p.is_dir() and not any(p.iterdir()):
                    p.rmdir()
            except OSError:
                pass
        elif kind == "grant_users_modify":
            # one-time: let normal (non-admin) runs write into this mod folder
            subprocess.run(["icacls", op[1], "/grant", "*S-1-5-32-545:(OI)(CI)M", "/T", "/Q"],
                           capture_output=True, creationflags=0x08000000)


def elevated_job_main(job_path):
    res = Path(job_path).with_suffix(".result")
    try:
        _apply_ops(load_json(job_path, []))
        save_json(res, {"ok": True})
    except Exception as e:
        save_json(res, {"ok": False, "error": str(e)})


def ensure_mod_folders(gd, cfg=None):
    """Make sure the pak target (and SpLocalContent plugin) exist and are writable."""
    cfg = cfg or get_config()
    tgt = pak_target(gd, cfg)
    ops = []
    root = gd / "Mods" if cfg.get("target") != "tilde" else tgt
    if not tgt.exists():
        ops.append(["mkdir", str(tgt)])
    if cfg.get("target") != "tilde":
        up = gd / "Mods" / "SpLocalContent" / UPLUGIN_NAME
        if not up.exists():
            ops.append(["write", str(up), json.dumps(DEFAULT_UPLUGIN, indent="\t")])
    if ops or not dir_writable(tgt if tgt.exists() else root):
        if not dir_writable(root if root.exists() else gd):
            ops.append(["grant_users_modify", str(root)])
        run_ops(ops)


# ----------------------------------------------------------- GameBanana ----
def http_get(url, timeout=30):
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read()


_cache = {}


def gb_json(path, ttl=600):
    now = time.time()
    hit = _cache.get(path)
    if hit and now - hit[0] < ttl:
        return hit[1]
    data = json.loads(http_get(GB_API + path))
    _cache[path] = (now, data)
    return data


def gb_characters(force=False):
    try:
        cats = gb_json(f"/Mod/Categories?_idCategoryRow={GB_SKINS_CAT}&_sSort=a_to_z&_bShowEmpty=true",
                       0 if force else 3600)
        chars = [{"id": c["_idRow"], "name": c["_sName"], "icon": c.get("_sIconUrl", ""),
                  "count": c.get("_nItemCount", 0)} for c in cats]
        save_json(CACHE_DIR / "characters.json", chars)
        return chars
    except Exception:
        cached = load_json(CACHE_DIR / "characters.json", None)
        if cached:
            return cached
        return [{"id": k, "name": v, "icon": "", "count": 0} for k, v in FALLBACK_CHARS.items()]


def cat_id_from_url(u):
    m = re.search(r"/cats/(\d+)", u or "")
    return int(m.group(1)) if m else None


def gb_all_mods(force=False):
    out, page = [], 1
    while True:
        d = gb_json(f"/Mod/Index?_nPage={page}&_nPerpage=50&_aFilters%5BGeneric_Game%5D={GB_GAME_ID}",
                    0 if force else 300)
        for x in d.get("_aRecords", []):
            imgs = (x.get("_aPreviewMedia") or {}).get("_aImages") or []
            thumb = ""
            if imgs:
                i = imgs[0]
                thumb = f'{i["_sBaseUrl"]}/{i.get("_sFile530") or i.get("_sFile220") or i["_sFile"]}'
            sub = x.get("_aSubCategory") or {}
            root = x.get("_aRootCategory") or {}
            out.append({
                "id": x["_idRow"], "name": x["_sName"], "thumb": thumb,
                "rootCat": root.get("_sName", ""), "charId": cat_id_from_url(sub.get("_sProfileUrl")),
                "charName": sub.get("_sName", ""), "nsfw": bool(x.get("_bHasContentRatings")),
                "likes": x.get("_nLikeCount", 0), "views": x.get("_nViewCount", 0),
                "added": x.get("_tsDateAdded", 0), "updated": x.get("_tsDateUpdated") or x.get("_tsDateModified", 0),
                "author": (x.get("_aSubmitter") or {}).get("_sName", ""), "url": x.get("_sProfileUrl", ""),
                "version": x.get("_sVersion", ""), "hasFiles": x.get("_bHasFiles", True),
            })
        meta = d.get("_aMetadata", {})
        if meta.get("_bIsComplete") or not d.get("_aRecords") or page > 40:
            break
        page += 1
    return out


def gb_mod(mod_id, ttl=300):
    d = gb_json(f"/Mod/{int(mod_id)}/ProfilePage", ttl)
    files = [{"id": f["_idRow"], "name": f["_sFile"], "size": f.get("_nFilesize", 0),
              "date": f.get("_tsDateAdded", 0), "desc": f.get("_sDescription", ""),
              "downloads": f.get("_nDownloadCount", 0), "clean": f.get("_sAvResult", "") in ("clean", "")}
             for f in d.get("_aFiles") or []]
    files.sort(key=lambda f: -f["date"])
    imgs = (d.get("_aPreviewMedia") or {}).get("_aImages") or []
    cat = d.get("_aCategory") or {}
    sup = d.get("_aSuperCategory") or {}
    is_char = sup.get("_idRow") == GB_SKINS_CAT
    return {
        "id": d["_idRow"], "name": d["_sName"], "files": files,
        "charId": cat.get("_idRow") if is_char else None,
        "charName": cat.get("_sName", "") if is_char else "",
        "rootCat": sup.get("_sName") or cat.get("_sName", ""),
        "nsfw": bool(d.get("_aContentRatings")),
        "thumb": f'{imgs[0]["_sBaseUrl"]}/{imgs[0].get("_sFile530") or imgs[0]["_sFile"]}' if imgs else "",
        "images": [f'{i["_sBaseUrl"]}/{i["_sFile"]}' for i in imgs[:8]],
        "text": d.get("_sText", ""), "url": d.get("_sProfileUrl", ""),
        "version": d.get("_sVersion", ""), "author": (d.get("_aSubmitter") or {}).get("_sName", ""),
    }


# ------------------------------------------------------- unpack & classify --
def extract_archive(archive, dest):
    dest = Path(dest)
    dest.mkdir(parents=True, exist_ok=True)
    if zipfile.is_zipfile(archive):
        with zipfile.ZipFile(archive) as z:
            for m in z.infolist():
                target = (dest / m.filename).resolve()
                if not str(target).startswith(str(dest.resolve())):
                    continue  # zip-slip guard
                z.extract(m, dest)
        return
    tar = Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32" / "tar.exe"  # bsdtar: zip/7z/rar
    r = subprocess.run([str(tar), "-xf", str(archive), "-C", str(dest)], capture_output=True, text=True,
                       creationflags=0x08000000)
    if r.returncode != 0:
        raise RuntimeError("Could not extract the archive: " + (r.stderr or "").strip()[:300])


def classify(root):
    """Return dict describing installable parts of an unpacked mod."""
    root = Path(root)
    files = [p for p in root.rglob("*") if p.is_file()]
    pak_dirs = {}
    plugin_files, ini_dirs, uplugin = [], set(), None
    for f in files:
        ext = f.suffix.lower()
        if ext in PAK_EXT:
            pak_dirs.setdefault(f.parent, []).append(f)
        elif ext in PLUGIN_EXT:
            plugin_files.append(f)
        elif f.name.lower() == UPLUGIN_NAME.lower():
            uplugin = f
        elif ext in XXMI_EXT:
            ini_dirs.add(f.parent)
    variants = []
    for d, fs in sorted(pak_dirs.items(), key=lambda kv: str(kv[0]).lower()):
        if not any(f.suffix.lower() == ".pak" for f in fs):
            continue
        label = str(d.relative_to(root)).replace("\\", " / ")
        if label in (".", ""):
            label = "Main"
        label = re.sub(r"Mods / SpLocalContent / Content / Paks / WindowsClient", "Main", label)
        variants.append({"name": label, "files": [str(f.relative_to(root)) for f in fs]})
    plugin = None
    if plugin_files:
        base = Path(os.path.commonpath([str(f.parent) for f in plugin_files]))
        # files living next to the dlls (configs, sideload folders...)
        pf = [str(p.relative_to(root)) for p in base.rglob("*")
              if p.is_file() and p.suffix.lower() not in PAK_EXT
              and not p.name.lower().startswith("readme") and p.suffix.lower() not in (".md",)]
        plugin = {"base": str(base.relative_to(root)), "files": pf}
    xxmi = None
    if ini_dirs and not variants:
        top = Path(os.path.commonpath([str(d) for d in ini_dirs]))
        if top == root and len(ini_dirs) == 1:
            top = next(iter(ini_dirs))
        xxmi = {"dir": str(top.relative_to(root))}
    kinds = [k for k, v in (("pak", variants), ("plugin", plugin), ("xxmi", xxmi)) if v]
    return {"variants": variants, "plugin": plugin, "xxmi": xxmi,
            "uplugin": str(uplugin.relative_to(root)) if uplugin else None,
            "kinds": kinds}


def guess_character(name):
    low = name.lower()
    chars = gb_characters()
    for c in chars:
        if c["name"].lower().replace(" ", "") in low.replace(" ", "").replace("_", ""):
            return c["id"], c["name"]
    for k, v in INTERNAL_NAMES.items():
        if k in low:
            for c in chars:
                if c["name"] == v:
                    return c["id"], c["name"]
    return None, ""


# ------------------------------------------------------ activate/deactivate --
def mod_dest_files(mod, gd, cfg):
    """[(src, dst)] for the active variant of a library mod."""
    lib = LIB_DIR / mod["key"]
    pairs = []
    v = mod.get("variants") or []
    if v:
        idx = min(mod.get("variant", 0), len(v) - 1)
        tgt = pak_target(gd, cfg)
        for rel in v[idx]["files"]:
            pairs.append((lib / rel, tgt / Path(rel).name))
    if mod.get("plugin") and cfg.get("allow_plugins"):
        base = Path(mod["plugin"]["base"])
        win64 = gd / "Binaries" / "Win64"
        for rel in mod["plugin"]["files"]:
            pairs.append((lib / rel, win64 / Path(rel).relative_to(base)))
    if mod.get("xxmi") and cfg.get("xxmi_mods_path"):
        src = lib / mod["xxmi"]["dir"]
        dst_root = Path(cfg["xxmi_mods_path"]) / f"SPMM_{mod['key']}"
        for p in src.rglob("*"):
            if p.is_file():
                pairs.append((p, dst_root / p.relative_to(src)))
    return pairs


def deactivate(key, mods, gd):
    m = mods.get(key)
    if not m:
        return
    ops = [["delete", p] for p in m.get("installed", []) if os.path.exists(p)]
    if ops:
        run_ops(ops)
    m["installed"], m["active"] = [], False


def activate(key, mods, gd, cfg):
    m = mods[key]
    if game_running():
        raise RuntimeError("Close the game first: it is locking the mod files.")
    # slot rule: one active skin per character
    if cfg.get("single_per_slot") and m.get("charId") and m.get("variants"):
        for k, o in mods.items():
            if k != key and o.get("active") and o.get("charId") == m["charId"] and o.get("variants"):
                deactivate(k, mods, gd)
    if m.get("active"):
        deactivate(key, mods, gd)
    if m.get("variants"):
        ensure_mod_folders(gd, cfg)
    pairs = mod_dest_files(m, gd, cfg)
    # file name clash with another active mod -> that mod is switched off
    dsts = {str(d).lower() for _, d in pairs}
    for k, o in mods.items():
        if k != key and o.get("active") and any(p.lower() in dsts for p in o.get("installed", [])):
            deactivate(k, mods, gd)
    if m.get("uplugin") and cfg.get("target") != "tilde":
        up = gd / "Mods" / "SpLocalContent" / UPLUGIN_NAME
        run_ops([["copy", str(LIB_DIR / key / m["uplugin"]), str(up)]])
    run_ops([["copy", str(s), str(d)] for s, d in pairs])
    m["installed"] = [str(d) for _, d in pairs]
    m["active"] = True


def reinstall_all(old_cfg, new_cfg):
    """Called when the target folder changes: move active mods."""
    gd = game_dir()
    if not gd:
        return
    with LOCK:
        mods = get_mods()
        active = [k for k, m in mods.items() if m.get("active")]
        for k in active:
            deactivate(k, mods, gd)
        for k in active:
            activate(k, mods, gd, new_cfg)
        save_mods(mods)


# ----------------------------------------------------------------- jobs ----
def new_job(title, silent=False):
    jid = uuid.uuid4().hex[:10]
    JOBS[jid] = {"id": jid, "title": title, "status": "running", "progress": 0, "stage": "Preparing",
                 "error": "", "started": time.time(), "key": None, "silent": silent}
    return JOBS[jid]


def download(url, dest, job, size_hint=0):
    try:
        return _download_urllib(url, dest, job)
    except Exception as e:
        # Some GameBanana file mirrors send an incomplete certificate chain that
        # Python's ssl rejects; Windows curl (Schannel) completes it itself.
        if "CERTIFICATE" not in str(e).upper() and "SSL" not in str(e).upper():
            raise
        return _download_curl(url, dest, job, size_hint)


def _download_curl(url, dest, job, size_hint):
    curl = Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32" / "curl.exe"
    if not curl.exists():
        raise RuntimeError("SSL error while downloading, and the system curl.exe was not found.")
    p = subprocess.Popen([str(curl), "-sSfL", "--retry", "2", "-A", UA, "-o", str(dest), url],
                         stdout=subprocess.PIPE, stderr=subprocess.PIPE, creationflags=0x08000000)
    while p.poll() is None:
        time.sleep(0.3)
        if size_hint and Path(dest).exists():
            job["progress"] = min(70, int(Path(dest).stat().st_size * 70 / size_hint))
    if p.returncode != 0:
        raise RuntimeError("Could not download the file: " + p.stderr.read().decode("utf-8", "ignore").strip()[:300])
    job["progress"] = 70
    return None


def _download_urllib(url, dest, job):
    req = urllib.request.Request(url, headers={"User-Agent": UA})
    with urllib.request.urlopen(req, timeout=60) as r:
        total = int(r.headers.get("Content-Length") or 0)
        cd = r.headers.get("Content-Disposition") or ""
        m = re.search(r'filename="?([^";]+)', cd)
        got = 0
        with open(dest, "wb") as f:
            while True:
                chunk = r.read(1 << 16)
                if not chunk:
                    break
                f.write(chunk)
                got += len(chunk)
                if total:
                    job["progress"] = int(got * 70 / total)
    return m.group(1) if m else None


def install_from_archive(job, archive, meta):
    """meta: key, name, charId, charName, thumb, nsfw, modId, fileId, fileName, version, url, rootCat"""
    key = meta["key"]
    job["stage"] = "Extracting"
    job["progress"] = max(job["progress"], 72)
    work = TMP_DIR / f"x_{uuid.uuid4().hex}"
    extract_archive(archive, work)
    # nested archives (archive inside archive) are unpacked too
    for inner in list(work.rglob("*")):
        if inner.suffix.lower() in (".zip", ".7z", ".rar") and inner.is_file():
            extract_archive(inner, inner.parent / inner.stem)
            inner.unlink()
    info = classify(work)
    if not info["kinds"]:
        shutil.rmtree(work, ignore_errors=True)
        raise RuntimeError("No mod files found in the archive (.pak/.utoc/.ucas, .asi/.dll or XXMI).")
    job["stage"] = "Installing"
    job["progress"] = 85
    lib = LIB_DIR / key
    with LOCK:
        mods = get_mods()
        old = mods.get(key)
        gd = game_dir()
        if old and old.get("active") and gd:
            deactivate(key, mods, gd)
        if lib.exists():
            shutil.rmtree(lib, ignore_errors=True)
        lib.parent.mkdir(parents=True, exist_ok=True)
        shutil.move(str(work), str(lib))
        mod = {**meta, **info, "variant": 0, "active": False, "installed": [],
               "installedAt": int(time.time())}
        if old:
            mod["variant"] = min(old.get("variant", 0), max(len(info["variants"]) - 1, 0))
            if old.get("charId") and not meta.get("charId"):
                mod["charId"], mod["charName"] = old["charId"], old.get("charName", "")
        mods[key] = mod
        cfg = get_config()
        if cfg.get("auto_activate") and gd:
            job["stage"] = "Enabling"
            activate(key, mods, gd, cfg)
        save_mods(mods)
    job["key"] = key
    job["progress"] = 100


def job_install_gb(job, mod_id, file_id=None):
    try:
        job["stage"] = "Getting mod info"
        info = gb_mod(mod_id, ttl=0)
        files = info["files"]
        if not files:
            raise RuntimeError("This mod has no files to download.")
        f = next((x for x in files if x["id"] == int(file_id)), None) if file_id else files[0]
        if not f:
            raise RuntimeError("File not found.")
        # one library entry per GameBanana mod: a new file replaces the old one
        key = f"gb{info['id']}"
        job["stage"] = "Downloading"
        TMP_DIR.mkdir(parents=True, exist_ok=True)
        ext = Path(f["name"]).suffix or ".zip"
        arc = TMP_DIR / f"dl_{uuid.uuid4().hex}{ext}"
        download(f"https://gamebanana.com/dl/{f['id']}", arc, job, f.get("size", 0))
        meta = {"key": key, "source": "gamebanana", "modId": info["id"], "fileId": f["id"],
                "fileName": f["name"], "fileDate": f["date"], "newestAtInstall": files[0]["date"],
                "name": info["name"],
                "charId": info["charId"], "charName": info["charName"], "rootCat": info["rootCat"],
                "thumb": info["thumb"], "nsfw": info["nsfw"], "version": info["version"],
                "url": info["url"], "author": info["author"]}
        if arc.suffix.lower() in PAK_EXT:  # bare .pak upload
            d = TMP_DIR / f"bare_{uuid.uuid4().hex}"
            d.mkdir(parents=True)
            shutil.move(str(arc), str(d / f["name"]))
            arc2 = TMP_DIR / f"bare_{uuid.uuid4().hex}.zip"
            shutil.make_archive(str(arc2.with_suffix("")), "zip", d)
            shutil.rmtree(d, ignore_errors=True)
            arc = arc2
        install_from_archive(job, arc, meta)
        try:
            arc.unlink()
        except OSError:
            pass
        job["status"] = "done"
        job["stage"] = "Done"
    except Exception as e:
        traceback.print_exc()
        job["status"] = "error"
        job["error"] = str(e)


def job_install_local(job, path):
    try:
        p = Path(path)
        cid, cname = guess_character(p.stem)
        key = "local_" + re.sub(r"[^a-zA-Z0-9]+", "_", p.stem)[:40] + "_" + uuid.uuid4().hex[:4]
        meta = {"key": key, "source": "local", "name": p.stem, "charId": cid, "charName": cname,
                "rootCat": "Skins" if cid else "", "thumb": "", "nsfw": False, "fileName": p.name}
        if p.suffix.lower() in PAK_EXT:  # a bare .pak: take its .ucas/.utoc neighbours along
            bare = TMP_DIR / f"bare_{uuid.uuid4().hex}"
            bare.mkdir(parents=True)
            for e in PAK_EXT:
                if p.with_suffix(e).exists():
                    shutil.copy2(p.with_suffix(e), bare)
            arc = Path(shutil.make_archive(str(bare), "zip", bare))
            shutil.rmtree(bare, ignore_errors=True)
            try:
                install_from_archive(job, arc, meta)
            finally:
                arc.unlink(missing_ok=True)
        else:
            install_from_archive(job, p, meta)
        job["status"], job["stage"] = "done", "Done"
    except Exception as e:
        traceback.print_exc()
        job["status"], job["error"] = "error", str(e)


def start_thread(fn, *a):
    threading.Thread(target=fn, args=a, daemon=True).start()


# ------------------------------------------------------- unmanaged import --
def unmanaged_files(gd):
    mods = get_mods()
    known = {p.lower() for m in mods.values() for p in m.get("installed", [])}
    out = []
    for folder in (gd / "Content" / "Paks" / "~mods",
                   gd / "Mods" / "SpLocalContent" / "Content" / "Paks" / "WindowsClient"):
        if folder.is_dir():
            for p in folder.rglob("*.pak"):
                if str(p).lower() not in known:
                    out.append(str(p))
    return out


def import_unmanaged(job):
    with LOCK:
        _import_unmanaged(job)


def _import_unmanaged(job):
    try:
        gd = game_dir()
        files = unmanaged_files(gd)
        mods = get_mods()
        n = 0
        for pak in files:
            pak = Path(pak)
            stem = pak.stem
            group = [pak.with_suffix(e) for e in (".pak", ".ucas", ".utoc", ".sig") if pak.with_suffix(e).exists()]
            label = pak.parent.name if pak.parent.name not in ("~mods", "WindowsClient") else stem
            key = "local_" + re.sub(r"[^a-zA-Z0-9]+", "_", label)[:40] + "_" + uuid.uuid4().hex[:4]
            lib = LIB_DIR / key
            lib.mkdir(parents=True, exist_ok=True)
            for f in group:
                shutil.copy2(f, lib / f.name)
            cid, cname = guess_character(label + " " + stem)
            mods[key] = {"key": key, "source": "local", "name": label, "charId": cid, "charName": cname,
                         "rootCat": "Skins" if cid else "", "thumb": "", "nsfw": False,
                         "variants": [{"name": "Main", "files": [f.name for f in group]}],
                         "plugin": None, "xxmi": None, "uplugin": None, "kinds": ["pak"],
                         "variant": 0, "installed": [], "active": False, "installedAt": int(time.time())}
            # originals are removed so the game only loads what the manager controls
            run_ops([["delete", str(f)] for f in group] + [["rmdir_empty", str(pak.parent)]])
            n += 1
        save_mods(mods)
        job["status"], job["stage"], job["progress"] = "done", f"Imported: {n}", 100
    except Exception as e:
        traceback.print_exc()
        job["status"], job["error"] = "error", str(e)


def job_check_updates(job):
    try:
        mods = get_mods()
        n = 0
        gbm = [m for m in mods.values() if m.get("source") == "gamebanana"]
        for i, m in enumerate(gbm):
            job["progress"] = int(i * 100 / max(len(gbm), 1))
            try:
                info = gb_mod(m["modId"], ttl=0)
            except Exception:
                continue
            # Several files of one mod are usually variants, not versions. Only files that
            # appeared after the mod was installed count as an update.
            seen = m.get("newestAtInstall") or m.get("installedAt", 0)
            fresh = [f for f in info["files"] if f["date"] > seen]
            if fresh:
                m["update"] = {"fileId": fresh[0]["id"], "name": fresh[0]["name"], "count": len(fresh)}
                n += 1
            else:
                m.pop("update", None)
        with LOCK:
            cur = get_mods()
            for m in gbm:
                # skip mods that were removed or reinstalled while we were checking
                if cur.get(m["key"], {}).get("installedAt") == m.get("installedAt"):
                    cur[m["key"]]["update"] = m.get("update")
            save_mods(cur)
        job["status"], job["stage"], job["progress"] = "done", f"Updates found: {n}", 100
    except Exception as e:
        job["status"], job["error"] = "error", str(e)


# ------------------------------------------------------------------ HTTP ---
def state():
    cfg = get_config()
    gd = game_dir()
    mods = get_mods()
    g = {"path": str(gd) if gd else "", "found": bool(gd), "running": game_running(),
         "target": str(pak_target(gd, cfg)) if gd else "", "unmanaged": unmanaged_files(gd) if gd else []}
    if gd:
        g["writable"] = dir_writable(pak_target(gd, cfg))
        g["launcher"] = str(gd.parent.parent / "Launcher.exe") if (gd.parent.parent / "Launcher.exe").exists() else ""
        try:
            g["version"] = (gd / "Content" / "Paks" / "version.txt").read_text().strip().split(":")[-1].strip()
        except OSError:
            g["version"] = ""
    return {"config": cfg, "game": g, "mods": list(mods.values()),
            "jobs": [j for j in JOBS.values() if time.time() - j["started"] < 600]}


class Server(ThreadingHTTPServer):
    """HTTP server that owns its port exclusively. Python's default sets
    SO_REUSEADDR, which on Windows lets several copies listen on one port."""
    allow_reuse_address = False
    daemon_threads = True
    request_queue_size = 128  # the default of 5 refuses connections when a page loads many files at once

    def server_bind(self):
        import socket
        if hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
            self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        super().server_bind()


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def _send(self, code, body, ctype="application/json; charset=utf-8"):
        if not isinstance(body, (bytes, bytearray)):
            body = json.dumps(body, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _origin_ok(self):
        # only our own page may call the API (blocks other sites in the browser)
        o = self.headers.get("Origin")
        return o is None or o in (f"http://127.0.0.1:{PORT}", f"http://localhost:{PORT}")

    def do_GET(self):
        u = urllib.parse.urlparse(self.path)
        q = dict(urllib.parse.parse_qsl(u.query))
        try:
            if u.path in ("/", "/index.html"):
                return self._send(200, UI_FILE.read_bytes(), "text/html; charset=utf-8")
            if u.path in STATIC:
                return self._send(200, (UI_DIR / u.path[1:]).read_bytes(), STATIC[u.path])
            if not self._origin_ok():
                return self._send(403, {"error": "forbidden"})
            if u.path == "/api/version":
                return self._send(200, {"version": APP_VERSION, "pid": os.getpid()})
            if u.path == "/api/state":
                LAST_SEEN[0] = time.time()
                return self._send(200, state())
            if u.path == "/api/characters":
                return self._send(200, gb_characters("force" in q))
            if u.path == "/api/gb/mods":
                return self._send(200, gb_all_mods("force" in q))
            if u.path == "/api/gb/mod":
                return self._send(200, gb_mod(q["id"]))
            return self._send(404, {"error": "not found"})
        except Exception as e:
            traceback.print_exc()
            return self._send(500, {"error": str(e)})

    def do_POST(self):
        if not self._origin_ok() or self.headers.get("Content-Type", "").split(";")[0] != "application/json":
            return self._send(403, {"error": "forbidden"})
        n = int(self.headers.get("Content-Length") or 0)
        body = json.loads(self.rfile.read(n) or b"{}")
        p = urllib.parse.urlparse(self.path).path
        try:
            return self._send(200, self.route(p, body) or {"ok": True})
        except Exception as e:
            traceback.print_exc()
            return self._send(400, {"error": str(e)})

    def route(self, p, b):
        if p == "/api/quit":  # a newer copy of the app is taking over
            threading.Thread(target=close_app, args=(self.server,), daemon=True).start()
            return {"ok": True}
        if p == "/api/show":  # the user started the app again: bring the open window forward
            return {"shown": show_window()}
        if p == "/api/install":
            job = new_job(b.get("name") or f"Mod {b['modId']}")
            start_thread(job_install_gb, job, b["modId"], b.get("fileId"))
            return job
        if p == "/api/install-local":
            job = new_job(Path(b["path"]).name)
            start_thread(job_install_local, job, b["path"])
            return job
        if p == "/api/pick-file":
            return {"path": pick_file()}
        if p == "/api/pick-folder":
            return {"path": pick_folder()}
        if p == "/api/import-unmanaged":
            job = new_job("Importing mods from the game folder")
            start_thread(import_unmanaged, job)
            return job
        if p == "/api/check-updates":
            job = new_job("Checking for updates")
            start_thread(job_check_updates, job)
            return job
        if p == "/api/config":
            old = get_config()
            if "game_path" in b and b["game_path"]:
                norm = normalize_game_dir(b["game_path"])
                if not norm:
                    raise RuntimeError("The game was not found in this folder (Content\\Paks and Binaries\\Win64 are required).")
                b["game_path"] = norm
            new = set_config(**b)
            if old.get("target") != new.get("target"):
                reinstall_all(old, new)
            return new
        if p == "/api/detect":
            found = detect_game()
            if found:
                set_config(game_path=found)
            return {"path": found}
        if p == "/api/launch":
            gd = game_dir()
            if not gd:
                raise RuntimeError("Game not found.")
            launcher = gd.parent.parent / "Launcher.exe"
            exe = launcher if launcher.exists() else gd.parent / "SilverPalaceClient.exe"
            os.startfile(str(exe))
            return {"ok": True}
        if p == "/api/open-folder":
            gd = game_dir()
            t = pak_target(gd) if b.get("what") == "mods" and gd else (LIB_DIR / b["key"] if b.get("key") else gd)
            t = Path(t)
            while not t.exists():
                t = t.parent
            os.startfile(str(t))
            return {"ok": True}
        with LOCK:
            mods = get_mods()
            gd = game_dir()
            key = b.get("key")
            if key and key not in mods:
                raise RuntimeError("Mod not found.")
            if p == "/api/toggle":
                if not gd:
                    raise RuntimeError("Choose the game folder first.")
                if b.get("active"):
                    activate(key, mods, gd, get_config())
                else:
                    if game_running():
                        raise RuntimeError("Close the game first: it is locking the mod files.")
                    deactivate(key, mods, gd)
            elif p == "/api/variant":
                mods[key]["variant"] = int(b["variant"])
                if mods[key].get("active") and gd:
                    activate(key, mods, gd, get_config())
            elif p == "/api/assign":
                cid = b.get("charId")
                mods[key]["charId"] = int(cid) if cid else None
                mods[key]["charName"] = b.get("charName", "")
            elif p == "/api/rename":
                mods[key]["name"] = str(b.get("name", ""))[:120] or mods[key]["name"]
            elif p == "/api/delete":
                if mods[key].get("active") and gd:
                    deactivate(key, mods, gd)
                shutil.rmtree(LIB_DIR / key, ignore_errors=True)
                del mods[key]
            elif p == "/api/disable-all":
                for k, m in mods.items():
                    if m.get("active") and gd:
                        deactivate(k, mods, gd)
            else:
                raise RuntimeError("unknown endpoint")
            save_mods(mods)
        return {"ok": True}


_DIALOG = r"""
import sys, tkinter as tk
from tkinter import filedialog
root = tk.Tk(); root.withdraw(); root.attributes("-topmost", True)
if sys.argv[1] == "file":
    p = filedialog.askopenfilename(parent=root, title="Mod archive",
        filetypes=[("Mod archives", "*.zip *.7z *.rar *.pak"), ("All files", "*.*")])
else:
    p = filedialog.askdirectory(parent=root, title="Silver Palace folder")
open(sys.argv[2], "w", encoding="utf-8").write(p or "")
"""


def _dialog(kind):
    """Native open dialog: from our own window, else tkinter in a short-lived child process."""
    if WINDOW[0] is not None:
        import webview
        if kind == "file":
            r = WINDOW[0].create_file_dialog(webview.FileDialog.OPEN, file_types=(
                "Mod archives (*.zip;*.7z;*.rar;*.pak)", "All files (*.*)"))
        else:
            r = WINDOW[0].create_file_dialog(webview.FileDialog.FOLDER)
        r = r[0] if isinstance(r, (list, tuple)) and r else r
        return os.path.normpath(r) if r else ""
    TMP_DIR.mkdir(parents=True, exist_ok=True)
    out = TMP_DIR / f"dialog_{uuid.uuid4().hex}.txt"
    if FROZEN:
        args = [sys.executable, "--dialog", kind, str(out)]
    else:
        args = [sys.executable, "-c", _DIALOG, kind, str(out)]
    subprocess.run(args, creationflags=0x08000000)
    try:
        p = out.read_text("utf-8").strip()
        out.unlink()
    except OSError:
        p = ""
    return os.path.normpath(p) if p else ""


def pick_file():
    return _dialog("file")


def pick_folder():
    return _dialog("folder")


# ---------------------------------------------------------------- window ---
WINDOW = [None]  # the pywebview window while it is open
HWND = [0]       # its native handle
LAST_SEEN = [time.time()]


def webview2_installed():
    """Without the WebView2 runtime pywebview would fall back to Internet Explorer."""
    import winreg
    key = r"Microsoft\EdgeUpdate\Clients\{F3017226-FE2A-4295-8BDF-00C3A9A7E4C5}"
    for root, base in ((winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\WOW6432Node"), (winreg.HKEY_LOCAL_MACHINE, "SOFTWARE"),
                       (winreg.HKEY_CURRENT_USER, "Software")):
        try:
            with winreg.OpenKey(root, base + "\\" + key) as k:
                if winreg.QueryValueEx(k, "pv")[0] not in ("", "0.0.0.0"):
                    return True
        except OSError:
            pass
    return False


def webview_profile():
    """WebView2 profile folder that is free to use. If the manager was killed, its WebView2
    can stay alive and keep the folder locked; a window on a locked folder stays empty."""
    folder = DATA_DIR / "webview"
    for n in range(1, 10):
        folder = DATA_DIR / ("webview" if n == 1 else f"webview-{n}")
        lock = folder / "EBWebView" / "lockfile"  # held open by a running WebView2
        for _ in range(12 if n == 1 else 1):  # a window closed a moment ago needs a little time
            try:
                lock.unlink(missing_ok=True)
                return folder
            except OSError:
                time.sleep(0.25)
    return folder


def run_window(url):
    """Show the UI in our own window; blocks until it is closed.
    Returns False if that is impossible here (no pywebview or no WebView2)."""
    try:
        if not webview2_installed():
            return False
        import webview
        import ctypes
        # own taskbar button and icon instead of the ones of python.exe
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("SilverPalaceModManager")
        win = webview.create_window("Silver Palace Mod Manager", url, width=1440, height=900, min_size=(900, 600),
                                    background_color="#191626", text_select=True)

        def on_shown(*_):
            HWND[0] = win.native.Handle.ToInt64()
            WINDOW[0] = win
            try:  # dark title bar (DWMWA_USE_IMMERSIVE_DARK_MODE)
                on = ctypes.c_int(1)
                ctypes.windll.dwmapi.DwmSetWindowAttribute(
                    ctypes.c_void_p(HWND[0]), 20, ctypes.byref(on), 4)
            except Exception:
                pass

        def on_closing(*_):
            WINDOW[0] = None

        win.events.shown += on_shown
        win.events.closing += on_closing
        webview.start(gui="edgechromium", private_mode=False, storage_path=str(webview_profile()),
                      icon=str(UI_DIR / "icon.ico"))
        return True
    except Exception:
        traceback.print_exc()
        return False
    finally:
        WINDOW[0] = None


def show_window():
    """Bring our window forward. Uses only non-blocking Win32 calls: this runs in a server
    thread, and waiting for the window's own thread here can deadlock."""
    if WINDOW[0] is None or not HWND[0]:
        return False
    import ctypes
    from ctypes import wintypes
    user32, hwnd = ctypes.windll.user32, wintypes.HWND(HWND[0])
    if user32.IsIconic(hwnd):
        user32.ShowWindowAsync(hwnd, 9)  # SW_RESTORE
    # to the top of the z-order: NOSIZE | NOMOVE | SHOWWINDOW | ASYNCWINDOWPOS
    user32.SetWindowPos(hwnd, wintypes.HWND(0), 0, 0, 0, 0, 0x0001 | 0x0002 | 0x0040 | 0x4000)
    user32.SetForegroundWindow(hwnd)
    return True


def allow_foreground(pid):
    """The copy the user just started has the focus; let the already running one take it."""
    import ctypes
    ctypes.windll.user32.AllowSetForegroundWindow(int(pid))


def close_app(srv):
    if WINDOW[0] is not None:
        WINDOW[0].destroy()  # main() then stops the server
    else:
        srv.shutdown()


def jobs_running():
    return any(j["status"] == "running" and not j["silent"] for j in JOBS.values())


def open_browser(url):
    """Fallback UI: an Edge/Chrome app window, or a tab in the default browser."""
    for exe in (r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
                r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
                r"C:\Program Files\Google\Chrome\Application\chrome.exe",
                os.path.expandvars(r"%LOCALAPPDATA%\Google\Chrome\Application\chrome.exe")):
        if os.path.exists(exe):
            prof = DATA_DIR / "window-profile"
            return subprocess.Popen([exe, f"--app={url}", f"--user-data-dir={prof}", "--window-size=1440,900",
                                     "--no-first-run", "--no-default-browser-check"])
    webbrowser.open(url)
    return None


def wait_browser_closed(proc):
    if proc is not None:
        proc.wait()  # our own app-window browser process ended
        return
    while time.time() - LAST_SEEN[0] < 180:  # regular browser tab: wait until the page stops polling
        time.sleep(2)


def running_instance():
    """{"version", "pid"} of the manager already listening on PORT, {} if it is too old to tell."""
    try:
        return json.loads(http_get(f"http://127.0.0.1:{PORT}/api/version", timeout=3))
    except Exception:
        return {}


def port_owner_pid():
    out = subprocess.run(["netstat", "-ano", "-p", "TCP"], capture_output=True, text=True,
                         creationflags=0x08000000).stdout
    for line in out.splitlines():
        parts = line.split()
        if len(parts) >= 5 and parts[1] == f"127.0.0.1:{PORT}" and parts[3].upper() == "LISTENING":
            return int(parts[4])
    return None


def _is_ours(pid):
    img = subprocess.run(["tasklist", "/FI", f"PID eq {pid}", "/FO", "CSV", "/NH"], capture_output=True,
                         text=True, creationflags=0x08000000).stdout.lower()
    return any(n in img for n in ("python", "silverpalacemodmanager"))


def post_local(path, timeout=5):
    req = urllib.request.Request(f"http://127.0.0.1:{PORT}{path}", data=b"{}", method="POST",
                                 headers={"Content-Type": "application/json", "User-Agent": UA})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read())


def stop_old_instance():
    """Close an older copy of the manager so this version serves the window."""
    try:
        post_local("/api/quit")
        return  # it shuts itself down
    except Exception:
        pass
    # builds before 1.1 have no /api/quit (and several of them could share the port):
    # end every listener on our port that is a python / manager process
    for _ in range(8):
        pid = port_owner_pid()
        if not pid or pid == os.getpid() or not _is_ours(pid):
            break
        subprocess.run(["taskkill", "/PID", str(pid), "/T", "/F"], capture_output=True, creationflags=0x08000000)
        time.sleep(0.3)


def bind_server():
    for _ in range(20):
        try:
            return Server(("127.0.0.1", PORT), Handler)
        except OSError:
            time.sleep(0.25)
    return None


def main():
    if len(sys.argv) > 2 and sys.argv[1] == "--elevated-job":
        return elevated_job_main(sys.argv[2])
    if len(sys.argv) > 2 and sys.argv[1] == "--dialog":  # frozen build only
        sys.argv = [sys.argv[0]] + sys.argv[2:]
        return exec(_DIALOG, {"__name__": "__dialog__"})
    url = f"http://127.0.0.1:{PORT}/"
    show_ui = "--no-ui" not in sys.argv
    try:
        srv = Server(("127.0.0.1", PORT), Handler)
    except OSError:
        other = running_instance()
        if other.get("version") == APP_VERSION:  # same version already open: just bring up its window
            if show_ui:
                allow_foreground(other["pid"])
                if not post_local("/api/show").get("shown"):
                    open_browser(url)
            return
        stop_old_instance()
        srv = bind_server()
        if srv is None:
            raise SystemExit(f"Port {PORT} is busy")
    for d in (LIB_DIR, TMP_DIR, CACHE_DIR):
        d.mkdir(parents=True, exist_ok=True)
    for old in TMP_DIR.glob("*"):
        shutil.rmtree(old, ignore_errors=True) if old.is_dir() else old.unlink(missing_ok=True)
    print(f"Silver Palace Mod Manager {APP_VERSION}: {url}")
    server = threading.Thread(target=srv.serve_forever, daemon=True)
    server.start()
    start_thread(job_check_updates, new_job("Checking for updates", silent=True))
    if show_ui:
        if not run_window(url):
            wait_browser_closed(open_browser(url))
        while jobs_running():  # let a download or installation finish
            time.sleep(0.5)
        srv.shutdown()
    while server.is_alive():
        server.join(1)


if __name__ == "__main__":
    main()
