"""
Голосовой помощник для Windows (офлайн, GigaAM через onnx-asr) с современным минималистичным GUI.
Версия 1.4.0:
- Полный редизайн интерфейса в стиле современного тёмного минимализма (без потери функционала)
- Исправлены голосовые команды громкости («тише», «громче», «тише на 20», «на максимум/минимум», «включи/выключи звук»)
- Встроенный Багрепорт / Обратная связь (отправка в GitHub Issues с логом или через Webhook/Telegram)
- Автообновление через GitHub Releases с просмотром патчноута и защитой личных конфигов
- Голосовые таймеры и напоминания со всплывающим окном поверх всех окон
- Работа с выделенным текстом (перевод, поиск, сохранение в заметки)
- Быстрое открытие системных папок Windows
- Настройка поведения кнопки закрытия окна (Х): сворачивать в трей или закрывать программу
"""

import ctypes
import difflib
import json
import logging
import os
import platform
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import tkinter as tk
from tkinter import ttk, filedialog, messagebox, scrolledtext
import urllib.parse
import urllib.request
import webbrowser
import winsound
import zipfile
from datetime import datetime
from pathlib import Path

import keyboard
import numpy as np
import onnx_asr
import pystray
import sounddevice as sd
from PIL import Image, ImageDraw

try:
    import comtypes
    from pycaw.pycaw import AudioUtilities, ISimpleAudioVolume
    HAVE_PYCAW = True
except Exception:
    HAVE_PYCAW = False

# ---------------------------------------------------------------------------
# ВЕРСИЯ И НАСТРОЙКИ GITHUB-ОБНОВЛЕНИЙ
# ---------------------------------------------------------------------------

APP_VERSION = "1.4.0"
# Укажите ваш GitHub логин/репозиторий (можно также менять в Настройках в GUI)
DEFAULT_GITHUB_REPO = "https://github.com/Neqrikc/voice-helper"

# ---------------------------------------------------------------------------
# ПУТИ И КОНФИГУРАЦИЯ
# ---------------------------------------------------------------------------

BASE_DIR = (
    Path(sys.executable).parent
    if getattr(sys, "frozen", False)
    else Path(__file__).resolve().parent
)

INTERNAL_DIR = Path(getattr(sys, "_MEIPASS", BASE_DIR))
MODEL_DIR = INTERNAL_DIR / "model" if (INTERNAL_DIR / "model").exists() else BASE_DIR / "model"

CONFIG_PATH = BASE_DIR / "config.json"
APPS_PATH = BASE_DIR / "apps.json"
MACROS_PATH = BASE_DIR / "macros.json"
SCENARIOS_PATH = BASE_DIR / "scenarios.json"
NOTES_PATH = BASE_DIR / "notes.md"
LOG_PATH = BASE_DIR / "voice_helper.log"

DEFAULT_CONFIG = {
    "push_to_talk": "f8",
    "quit_hotkey": "ctrl+alt+q",
    "model_name": "gigaam-v3-e2e-rnnt",
    "quantization": "int8",
    "search_url": "https://yandex.ru/search/?text={}",
    "translate_url": "https://translate.yandex.ru/?lang=en-ru&text={}",
    "volume_step": 10,
    "max_recording_seconds": 25,
    "input_device": None,
    "start_minimized": False,
    "close_to_tray": True,
    "enable_beeps": True,
    "github_repo": DEFAULT_GITHUB_REPO,
    "auto_check_updates": True,
}

DEFAULT_APPS = {
    "steam": {
        "aliases": ["steam", "стим", "стем", "стима"],
        "target": "steam://open/main",
        "process": "steam.exe",
    },
    "discord": {
        "aliases": ["discord", "дискорд", "дискорт", "дс"],
        "target": "discord://",
        "process": "Discord.exe",
    },
    "telegram": {
        "aliases": ["telegram", "телеграм", "телеграмм", "телега", "телегу", "тг"],
        "target": "tg://",
        "process": "Telegram.exe",
    },
    "chrome": {
        "aliases": ["chrome", "хром", "гугл хром"],
        "target": "chrome",
        "process": "chrome.exe",
    },
    "edge": {
        "aliases": ["edge", "эдж", "майкрософт эдж", "microsoft tage", "браузер", "яндекс"],
        "target": "msedge.exe",
        "process": "msedge.exe",
    },
    "yandex_browser": {
        "aliases": ["яндекс браузер"],
        "target": "https://yandex.ru",
        "process": "browser.exe",
    },
    "youtube": {
        "aliases": ["youtube", "ютуб", "ютюб", "ю туб"],
        "target": "https://www.youtube.com",
        "process": "",
    },
    "calculator": {
        "aliases": ["калькулятор", "кальк"],
        "target": "calc.exe",
        "process": "CalculatorApp.exe",
    },
    "notepad": {
        "aliases": ["блокнот", "ноутпад"],
        "target": "notepad.exe",
        "process": "notepad.exe",
    },
    "taskmgr": {
        "aliases": ["диспетчер задач", "диспетчер", "таск менеджер"],
        "target": "taskmgr.exe",
        "process": "Taskmgr.exe",
    },
}

DEFAULT_MACROS = {
    "мут в дискорде": {
        "aliases": ["выключи микрофон в дискорде", "мут в дискорде", "замуть микрофон"],
        "action_type": "hotkey",
        "value": "ctrl+shift+m",
    },
    "свернуть окно": {
        "aliases": ["сверни окно", "убери окно"],
        "action_type": "hotkey",
        "value": "windows+down",
    },
}

DEFAULT_SCENARIOS = {
    "игровой режим": {
        "aliases": ["игровой режим", "режим игры", "пора играть"],
        "steps": [
            {"type": "app_open", "value": "steam"},
            {"type": "app_open", "value": "discord"},
            {"type": "volume", "value": "60"},
        ],
    },
    "рабочий режим": {
        "aliases": ["рабочий режим", "режим работы"],
        "steps": [
            {"type": "app_close", "value": "steam"},
            {"type": "app_open", "value": "telegram"},
            {"type": "volume", "value": "30"},
        ],
    },
}

SAMPLE_RATE = 16000
CLOSE_OR_OFF = r"\b(?:закро\w*|выключ\w*|выруб\w*|убе\w*|заверш\w*|останов\w*|отключ\w*)\b"
OFF = r"\b(?:выключ\w*|отключ\w*|выруб\w*|заглуш\w*)\b"

logging.basicConfig(
    filename=str(LOG_PATH),
    level=logging.INFO,
    format="%(asctime)s %(message)s",
    encoding="utf-8",
)

gui_app = None
active_timers: list[dict] = []
timers_lock = threading.Lock()


def log(msg: str) -> None:
    logging.info(msg)
    if gui_app is not None:
        try:
            gui_app.append_log(f"[{datetime.now().strftime('%H:%M:%S')}] {msg}")
        except Exception:
            pass


def beep(*tones: tuple[int, int]) -> None:
    if not CONFIG.get("enable_beeps", True):
        return

    def _run():
        for freq, dur in tones:
            try:
                winsound.Beep(freq, dur)
            except Exception:
                pass

    threading.Thread(target=_run, daemon=True).start()


def load_json_file(path: Path, default_data: dict) -> dict:
    if not path.exists():
        save_json_file(path, default_data)
        return json.loads(json.dumps(default_data))
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(default_data, dict):
            changed = False
            for k, v in default_data.items():
                if k not in data:
                    data[k] = v
                    changed = True
            if changed:
                save_json_file(path, data)
        return data
    except Exception:
        logging.exception(f"Ошибка чтения {path}")
        return json.loads(json.dumps(default_data))


def save_json_file(path: Path, data: dict) -> None:
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")


CONFIG = load_json_file(CONFIG_PATH, DEFAULT_CONFIG)
APPS_DB = load_json_file(APPS_PATH, DEFAULT_APPS)
MACROS_DB = load_json_file(MACROS_PATH, DEFAULT_MACROS)
SCENARIOS_DB = load_json_file(SCENARIOS_PATH, DEFAULT_SCENARIOS)

# ---------------------------------------------------------------------------
# АВТООБНОВЛЕНИЕ ЧЕРЕЗ GITHUB RELEASES (С ПАТЧНОУТОМ)
# ---------------------------------------------------------------------------

def parse_version(v_str: str) -> tuple[int, ...]:
    nums = re.findall(r"\d+", v_str or "0")
    return tuple(int(x) for x in nums) if nums else (0,)


def check_github_update(silent: bool = True) -> None:
    repo = CONFIG.get("github_repo", "").strip()
    if not repo or "YOUR_GITHUB_USERNAME" in repo:
        if not silent and gui_app:
            gui_app.root.after(0, lambda: messagebox.showinfo(
                "Обновление",
                "Укажите ваш репозиторий GitHub (например: Ivan/VoiceHelper) на вкладке «Настройки»."
            ))
        return

    api_url = f"https://api.github.com/repos/{repo}/releases/latest"
    try:
        req = urllib.request.Request(api_url, headers={"User-Agent": "VoiceHelper-Updater"})
        with urllib.request.urlopen(req, timeout=8) as resp:
            release = json.loads(resp.read().decode("utf-8"))
    except Exception as e:
        log(f"Проверка обновлений: не удалось связаться с GitHub ({e})")
        if not silent and gui_app:
            gui_app.root.after(0, lambda: messagebox.showwarning("Ошибка обновления", f"Не удалось проверить обновления:\n{e}"))
        return

    latest_tag = release.get("tag_name", "").strip()
    patch_notes = release.get("body", "").strip() or "Описание изменений не указано."
    assets = release.get("assets", [])

    if parse_version(latest_tag) <= parse_version(APP_VERSION):
        log(f"Установлена актуальная версия ({APP_VERSION})")
        if not silent and gui_app:
            gui_app.root.after(0, lambda: messagebox.showinfo(
                "Обновлений нет",
                f"У вас установлена последняя версия VoiceHelper ({APP_VERSION})."
            ))
        return

    download_url = None
    asset_name = ""
    for asset in assets:
        name = asset.get("name", "")
        if name.lower().endswith((".zip", ".exe")):
            download_url = asset.get("browser_download_url")
            asset_name = name
            if name.lower().endswith(".zip"):
                break

    if not download_url:
        log(f"Найдена версия {latest_tag}, но в релизе нет файла .zip или .exe")
        if not silent and gui_app:
            gui_app.root.after(0, lambda: messagebox.showwarning(
                "Обновление",
                f"Найдена версия {latest_tag}, но автор не прикрепил архив обновления (.zip) к релизу."
            ))
        return

    log(f"Доступно обновление: {latest_tag} (текущая {APP_VERSION})")
    if gui_app:
        gui_app.root.after(0, lambda: gui_app.show_update_dialog(latest_tag, patch_notes, download_url, asset_name))


def download_and_install_update(download_url: str, asset_name: str) -> None:
    if not getattr(sys, "frozen", False):
        if gui_app:
            gui_app.root.after(0, lambda: messagebox.showinfo(
                "Режим разработки",
                "Автозамена работает для собранного VoiceHelper.exe. Скачайте релиз вручную или соберите .exe."
            ))
        return

    try:
        log("Скачиваю обновление...")
        tmp_dir = Path(tempfile.mkdtemp(prefix="vh_update_"))
        pkg_path = tmp_dir / asset_name

        req = urllib.request.Request(download_url, headers={"User-Agent": "VoiceHelper-Updater"})
        with urllib.request.urlopen(req, timeout=60) as resp, open(pkg_path, "wb") as out:
            shutil.copyfileobj(resp, out)

        extract_dir = tmp_dir / "extracted"
        extract_dir.mkdir(parents=True, exist_ok=True)

        if asset_name.lower().endswith(".zip"):
            with zipfile.ZipFile(pkg_path, "r") as zf:
                zf.extractall(extract_dir)
            items = list(extract_dir.iterdir())
            source_dir = items[0] if len(items) == 1 and items[0].is_dir() else extract_dir
        else:
            shutil.copy2(pkg_path, extract_dir / "VoiceHelper.exe")
            source_dir = extract_dir

        # Защищаем личные настройки пользователя от перезаписи
        for protected in ("config.json", "apps.json", "macros.json", "scenarios.json", "notes.md", "voice_helper.log"):
            p_file = source_dir / protected
            if p_file.exists():
                p_file.unlink()

        exe_path = Path(sys.executable)
        target_dir = BASE_DIR
        bat_path = tmp_dir / "apply_update.bat"

        bat_content = f"""@echo off
chcp 65001 >nul
timeout /t 2 /nobreak >nul
taskkill /f /im "{exe_path.name}" >nul 2>&1
timeout /t 1 /nobreak >nul
xcopy /s /e /y /q "{source_dir}\\*" "{target_dir}\\" >nul
start "" "{exe_path}"
rmdir /s /q "{tmp_dir}" >nul 2>&1
"""
        bat_path.write_text(bat_content, encoding="utf-8")
        log("Перезапускаю программу для установки обновления...")
        subprocess.Popen(["cmd", "/c", str(bat_path)], creationflags=0x08000000)

        if gui_app:
            gui_app.root.after(200, gui_app.quit_application)
        else:
            os._exit(0)
    except Exception as e:
        logging.exception("Ошибка установки обновления")
        log(f"Ошибка установки обновления: {e}")
        if gui_app:
            gui_app.root.after(0, lambda: messagebox.showerror("Ошибка обновления", f"Не удалось установить обновление:\n{e}"))

# ---------------------------------------------------------------------------
# СИСТЕМНЫЕ УТИЛИТЫ (WINDOWS ОКНА, ПАПКИ, БУФЕР ОБМЕНА, ТАЙМЕРЫ, ЗВУК)
# ---------------------------------------------------------------------------

def normalize(text: str, keep_colon: bool = False) -> str:
    text = text.lower().strip()
    pattern = r"[^a-zа-яё0-9\s:-]" if keep_colon else r"[^a-zа-яё0-9\s-]"
    text = re.sub(pattern, " ", text)
    return re.sub(r"\s+", " ", text).strip()


def get_running_windows() -> list[dict]:
    results = []
    seen_exes = set()
    user32 = ctypes.windll.user32
    kernel32 = ctypes.windll.kernel32
    psapi = ctypes.windll.psapi

    EnumWindowsProc = ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.c_void_p, ctypes.c_void_p)

    def foreach_window(hwnd, _lparam):
        if not user32.IsWindowVisible(hwnd):
            return True
        length = user32.GetWindowTextLengthW(hwnd)
        if length == 0:
            return True
        buff = ctypes.create_unicode_buffer(length + 1)
        user32.GetWindowTextW(hwnd, buff, length + 1)
        title = buff.value.strip()
        if not title or title in ("Program Manager", "Settings", "Параметры"):
            return True

        pid = ctypes.c_ulong()
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        h_proc = kernel32.OpenProcess(0x0410, False, pid.value)
        if h_proc:
            exe_buff = ctypes.create_unicode_buffer(1024)
            if psapi.GetModuleFileNameExW(h_proc, None, exe_buff, 1024) > 0:
                exe_path = exe_buff.value
                proc_name = os.path.basename(exe_path)
                if proc_name.lower() not in ("applicationframehost.exe", "explorer.exe", "voicehelper.exe"):
                    key = (proc_name.lower(), title[:35])
                    if key not in seen_exes:
                        seen_exes.add(key)
                        results.append({
                            "title": title[:45],
                            "path": exe_path,
                            "process": proc_name,
                        })
            kernel32.CloseHandle(h_proc)
        return True

    user32.EnumWindows(EnumWindowsProc(foreach_window), 0)
    return results


def get_startup_shortcut_path() -> Path:
    startup_dir = Path(os.environ.get("APPDATA", "")) / r"Microsoft\Windows\Start Menu\Programs\Startup"
    return startup_dir / "VoiceHelper.lnk"


def is_autostart_enabled() -> bool:
    return get_startup_shortcut_path().exists()


def set_autostart(enable: bool) -> bool:
    lnk = get_startup_shortcut_path()
    if not enable:
        if lnk.exists():
            lnk.unlink()
        return True
    target_exe = sys.executable
    args = "" if getattr(sys, "frozen", False) else f'"{Path(__file__).resolve()}"'
    work_dir = str(BASE_DIR)
    ps_script = (
        f'$ws = New-Object -ComObject WScript.Shell; '
        f'$s = $ws.CreateShortcut("{lnk}"); '
        f'$s.TargetPath = "{target_exe}"; '
        f'$s.Arguments = \'{args}\'; '
        f'$s.WorkingDirectory = "{work_dir}"; '
        f'$s.Save()'
    )
    res = subprocess.run(["powershell", "-NoProfile", "-Command", ps_script], creationflags=0x08000000)
    return res.returncode == 0


def launch_target(target: str) -> None:
    target = target.strip()
    if not target:
        return
    try:
        if target.startswith(("http://", "https://")):
            webbrowser.open(target)
        elif "://" in target or os.path.exists(target):
            os.startfile(target)
        else:
            subprocess.Popen(target, shell=True)
    except Exception as e:
        log(f"Ошибка запуска {target}: {e}")


def kill_process_name(proc_name: str) -> bool:
    proc_name = proc_name.strip()
    if not proc_name:
        return False
    res = subprocess.run(["taskkill", "/f", "/im", proc_name], creationflags=0x08000000)
    return res.returncode == 0


def press_hotkey(keys: str) -> None:
    try:
        keyboard.send(keys)
    except Exception as e:
        log(f"Ошибка нажатия клавиш {keys}: {e}")


def _send_vk_media(vk_code: int, times: int = 1) -> None:
    """Резервное управление громкостью через системные виртуальные клавиши Windows."""
    user32 = ctypes.windll.user32
    KEYEVENTF_KEYUP = 0x0002
    for _ in range(max(1, times)):
        user32.keybd_event(vk_code, 0, 0, 0)
        time.sleep(0.015)
        user32.keybd_event(vk_code, 0, KEYEVENTF_KEYUP, 0)
        time.sleep(0.015)


def set_system_volume(percent: float) -> bool:
    percent = max(0.0, min(100.0, float(percent)))
    if HAVE_PYCAW:
        try:
            devices = AudioUtilities.GetSpeakers()
            volume = devices.EndpointVolume
            volume.SetMasterVolumeLevelScalar(percent / 100.0, None)
            try:
                if percent > 0 and volume.GetMute():
                    volume.SetMute(0, None)
            except Exception:
                pass
            return True
        except Exception as e:
            log(f"Ошибка pycaw ({e}), использую клавиши Windows")

    if percent == 0:
        _send_vk_media(0xAD, 1)
        return True
    _send_vk_media(0xAE, 50)
    steps = int(round(percent / 2.0))
    if steps > 0:
        _send_vk_media(0xAF, steps)
    return True


def change_system_volume(delta: float) -> float | None:
    if HAVE_PYCAW:
        try:
            devices = AudioUtilities.GetSpeakers()
            volume = devices.EndpointVolume
            cur = volume.GetMasterVolumeLevelScalar() * 100.0
            new_val = max(0.0, min(100.0, cur + delta))
            volume.SetMasterVolumeLevelScalar(new_val / 100.0, None)
            try:
                if new_val > 0 and volume.GetMute():
                    volume.SetMute(0, None)
            except Exception:
                pass
            return round(new_val)
        except Exception as e:
            log(f"Ошибка pycaw ({e}), переключаюсь на системные кнопки громкости")

    steps = max(1, int(round(abs(delta) / 2.0)))
    vk = 0xAF if delta > 0 else 0xAE
    _send_vk_media(vk, steps)
    return None


def set_mute_state(mute: bool) -> bool:
    if HAVE_PYCAW:
        try:
            devices = AudioUtilities.GetSpeakers()
            volume = devices.EndpointVolume
            volume.SetMute(1 if mute else 0, None)
            return True
        except Exception:
            pass
    _send_vk_media(0xAD, 1)
    return True


def set_app_volume(proc_name: str, percent: float) -> bool:
    if not HAVE_PYCAW or not proc_name:
        return False
    try:
        sessions = AudioUtilities.GetAllSessions()
        found = False
        for session in sessions:
            if session.Process and session.Process.name().lower() == proc_name.lower():
                vol = session._ctl.QueryInterface(ISimpleAudioVolume)
                vol.SetMasterVolume(max(0.0, min(1.0, percent / 100.0)), None)
                found = True
        return found
    except Exception:
        return False


def get_selected_text() -> str:
    if gui_app is None:
        return ""
    try:
        keyboard.send("ctrl+c")
        time.sleep(0.18)
        result = []
        done = threading.Event()

        def _read_clip():
            try:
                result.append(gui_app.root.clipboard_get())
            except Exception:
                result.append("")
            finally:
                done.set()

        gui_app.root.after(0, _read_clip)
        done.wait(timeout=1.5)
        return result[0].strip() if result else ""
    except Exception as e:
        log(f"Ошибка чтения выделенного текста: {e}")
        return ""


def open_system_folder(t: str) -> bool:
    user_home = Path.home()
    folders = [
        (r"\b(?:загрузк\w*|скачанн\w*)\b", user_home / "Downloads", "Загрузки"),
        (r"\b(?:скриншот\w*|снимк\w*\s+экрана)\b", user_home / "Pictures" / "Screenshots", "Скриншоты"),
        (r"\b(?:документ\w*)\b", user_home / "Documents", "Документы"),
        (r"\b(?:изображени\w*|картинк\w*|фотк\w*|фотографи\w*)\b", user_home / "Pictures", "Изображения"),
        (r"\b(?:видео|клип\w*|запис\w*)\b", user_home / "Videos", "Видео"),
        (r"\b(?:музык\w*|аудио)\b", user_home / "Music", "Музыка"),
        (r"\b(?:рабоч\w*\s+стол\w*)\b", user_home / "Desktop", "Рабочий стол"),
        (r"\b(?:корзин\w*)\b", "shell:RecycleBinFolder", "Корзина"),
        (r"\b(?:папк\w*\s+помощник\w*|папк\w*\s+программ\w*)\b", BASE_DIR, "Папка VoiceHelper"),
    ]
    if not re.search(r"\b(?:откро\w*|покаж\w*|папк\w*)\b", t):
        return False

    for pattern, path_obj, label in folders:
        if re.search(pattern, t):
            try:
                if isinstance(path_obj, str):
                    os.startfile(path_obj)
                else:
                    if not path_obj.exists() and label == "Скриншоты":
                        path_obj = user_home / "Pictures"
                    os.startfile(str(path_obj))
                log(f"Открыта папка: {label}")
                return True
            except Exception as e:
                log(f"Не удалось открыть папку {label}: {e}")
                return False
    return False


# ---------------------------------------------------------------------------
# ГОЛОСОВЫЕ ТАЙМЕРЫ И НАПОМИНАНИЯ
# ---------------------------------------------------------------------------

def parse_duration_seconds(text: str) -> tuple[int, str]:
    words_to_nums = {
        "один": 1, "одну": 1, "одна": 1,
        "два": 2, "две": 2,
        "три": 3, "четыре": 4, "пять": 5, "шесть": 6, "семь": 7, "восемь": 8, "девять": 9, "десять": 10,
        "пятнадцать": 15, "двадцать": 20, "тридцать": 30, "сорок": 40, "пятьдесят": 50,
    }
    cleaned = text
    for w, n in words_to_nums.items():
        cleaned = re.sub(rf"\b{w}\b", str(n), cleaned)

    total_sec = 0
    matched_spans = []

    if re.search(r"\bполчаса\b", cleaned):
        total_sec += 1800
        cleaned = re.sub(r"\bполчаса\b", "", cleaned)
    if re.search(r"\bполторы\s+минут\w*\b", cleaned):
        total_sec += 90
        cleaned = re.sub(r"\bполторы\s+минут\w*\b", "", cleaned)

    for m in re.finditer(r"(\d+)\s*(час\w*|минут\w*|мин|секунд\w*|сек)\b", cleaned):
        val = int(m.group(1))
        unit = m.group(2)
        if unit.startswith("час"):
            total_sec += val * 3600
        elif unit.startswith("мин"):
            total_sec += val * 60
        elif unit.startswith("сек"):
            total_sec += val
        matched_spans.append(m.group(0))

    label = cleaned
    for sp in matched_spans:
        label = label.replace(sp, "")
    label = re.sub(r"\b(?:постав\w*|завед\w*|установ\w*|таймер\w*|напомн\w*|через|на|мне|о том что|чтобы)\b", " ", label)
    label = re.sub(r"\s+", " ", label).strip()
    return total_sec, label


def start_voice_timer(seconds: int, label: str) -> None:
    end_ts = time.time() + seconds
    title = label if label else "Время вышло!"
    timer_id = int(time.time() * 1000)

    with timers_lock:
        active_timers.append({"id": timer_id, "end": end_ts, "label": title, "seconds": seconds})

    mins, secs = divmod(seconds, 60)
    hrs, mins = divmod(mins, 60)
    human_time = f"{hrs} ч {mins} мин" if hrs else (f"{mins} мин {secs} сек" if secs else f"{mins} мин")
    log(f"Таймер запущен на {human_time}: «{title}»")

    def _worker():
        while True:
            with timers_lock:
                exists = any(t["id"] == timer_id for t in active_timers)
            if not exists:
                return
            rem = end_ts - time.time()
            if rem <= 0:
                break
            time.sleep(min(0.5, rem))

        with timers_lock:
            active_timers[:] = [t for t in active_timers if t["id"] != timer_id]

        log(f"Таймер сработал: «{title}»")
        beep((880, 180), (1175, 180), (1396, 260))
        if gui_app:
            gui_app.root.after(0, lambda: gui_app.show_timer_popup(title))

    threading.Thread(target=_worker, daemon=True).start()


def format_remaining_timers() -> str:
    now = time.time()
    with timers_lock:
        items = [t for t in active_timers if t["end"] > now]
    if not items:
        return "Активных таймеров сейчас нет"
    parts = []
    for t in items:
        rem = int(t["end"] - now)
        m, s = divmod(rem, 60)
        h, m = divmod(m, 60)
        t_str = f"{h}ч {m}м {s}с" if h else f"{m}м {s}с"
        parts.append(f"«{t['label']}» — осталось {t_str}")
    return "; ".join(parts)


# ---------------------------------------------------------------------------
# ОБРАБОТКА ГОЛОСОВЫХ КОМАНД
# ---------------------------------------------------------------------------

def match_by_aliases(text: str, db: dict):
    best_key = None
    best_score = 0.0
    for key, item in db.items():
        aliases = [normalize(a) for a in item.get("aliases", []) if a.strip()]
        for alias in aliases:
            if not alias:
                continue
            if alias in text:
                score = 1.0 + len(alias) * 0.01
                if score > best_score:
                    best_score = score
                    best_key = key
            else:
                ratio = difflib.SequenceMatcher(None, alias, text).ratio()
                if ratio >= 0.82 and ratio > best_score:
                    best_score = ratio
                    best_key = key
    return (best_key, db[best_key]) if best_key else None


def execute_scenario(name: str, scen: dict) -> None:
    log(f"Запуск сценария: {name}")
    for step in scen.get("steps", []):
        stype = step.get("type", "")
        val = str(step.get("value", "")).strip()
        if stype == "app_open" and val in APPS_DB:
            launch_target(APPS_DB[val].get("target", ""))
        elif stype == "app_close" and val in APPS_DB:
            kill_process_name(APPS_DB[val].get("process", ""))
        elif stype == "hotkey" and val:
            press_hotkey(val)
        elif stype == "volume" and val.isdigit():
            set_system_volume(float(val))
        elif stype == "url" and val:
            launch_target(val)
        elif stype == "delay":
            try:
                time.sleep(min(10.0, float(val)))
            except ValueError:
                pass
        time.sleep(0.15)


def handle_single_command(t: str) -> bool:
    search_url = CONFIG.get("search_url", "https://yandex.ru/search/?text={}")
    translate_url = CONFIG.get("translate_url", "https://translate.yandex.ru/?lang=en-ru&text={}")

    # 1. Работа с выделенным текстом
    if re.search(r"\bвыделенн\w*\b", t):
        selected = get_selected_text()
        if not selected:
            log("Не удалось получить выделенный текст (ничего не выделено)")
            return False
        if re.search(r"\bперевед\w*\b", t):
            webbrowser.open(translate_url.format(urllib.parse.quote(selected)))
            log(f"Перевод выделенного текста ({len(selected)} симв.)")
            return True
        if re.search(r"\b(?:найди|найти|поищи|погугли|загугли)\b", t):
            webbrowser.open(search_url.format(urllib.parse.quote(selected)))
            log(f"Поиск выделенного текста: {selected[:40]}")
            return True
        if re.search(r"\b(?:запиши|сохран\w*|заметк\w*)\b", t):
            with open(NOTES_PATH, "a", encoding="utf-8") as f:
                f.write(f"- [{datetime.now().strftime('%Y-%m-%d %H:%M')}] {selected}\n")
            log("Выделенный текст сохранён в заметки (notes.md)")
            return True

    # 2. Голосовые таймеры и напоминания
    if re.search(r"\b(?:сколько\s+осталось|статус\s+таймер\w*|какие\s+таймер\w*)\b", t):
        log(format_remaining_timers())
        return True

    if re.search(r"\b(?:отмен\w*|удал\w*|сброс\w*|останов\w*)\s+таймер\w*\b", t):
        with timers_lock:
            cnt = len(active_timers)
            active_timers.clear()
        log(f"Отменено таймеров: {cnt}")
        return True

    if re.search(r"\b(?:таймер\w*|напомн\w*)\b", t):
        secs, label = parse_duration_seconds(t)
        if secs > 0:
            start_voice_timer(secs, label)
            return True

    # 3. Заметки
    note_m = re.search(r"^(?:запиши\s+заметк\w*|сделай\s+заметк\w*|заметк\w*|запиши)\s+(.+)$", t)
    if note_m and note_m.group(1):
        with open(NOTES_PATH, "a", encoding="utf-8") as f:
            f.write(f"- [{datetime.now().strftime('%Y-%m-%d %H:%M')}] {note_m.group(1)}\n")
        log(f"Заметка сохранена: {note_m.group(1)}")
        return True

    # 4. Пользовательские сценарии
    scen = match_by_aliases(t, SCENARIOS_DB)
    if scen:
        threading.Thread(target=execute_scenario, args=(scen[0], scen[1]), daemon=True).start()
        return True

    # 5. Пользовательские макросы и действия
    macro = match_by_aliases(t, MACROS_DB)
    if macro:
        m_name, m_data = macro
        atype = m_data.get("action_type", "hotkey")
        val = m_data.get("value", "")
        if atype == "hotkey" and val:
            press_hotkey(val)
            log(f"Макрос (клавиши): {m_name} -> {val}")
            return True
        elif atype == "text" and val:
            keyboard.write(val)
            log(f"Макрос (текст): {m_name}")
            return True
        elif atype == "command" and val:
            subprocess.Popen(val, shell=True)
            log(f"Макрос (команда): {m_name}")
            return True

    # 6. Системные папки Windows
    if open_system_folder(t):
        return True

    # 7. Поиск в интернете
    m = re.search(r"\b(?:найди|найти|поищи|погугли|загугли)\b(?: мне)?(?: (?:в|по) (?:интернет\w*|гугл\w*|яндекс\w*))?\s*(.+)$", t)
    if m and m.group(1):
        webbrowser.open(search_url.format(urllib.parse.quote(m.group(1))))
        log(f"Поиск: {m.group(1)}")
        return True

    # 8. Громкость и звук («тише», «громче», «тише на 20», «громкость 50», «на максимум», «включи/выключи звук»)
    if re.search(r"\b(?:громкост\w*|звук\w*|погромче|потише|громче|тише|мут|без\s+звука)\b", t):
        step = float(CONFIG.get("volume_step", 10))

        num_m = re.search(r"\b(\d{1,3})\b", t)
        if num_m:
            val = int(num_m.group(1))
            if re.search(r"\bна\s+\d{1,3}\b", t) and re.search(r"\b(?:тише|потише|убав\w*|уменьш\w*)\b", t):
                new_v = change_system_volume(-val)
                log(f"Громкость уменьшена на {val}%" + (f" (сейчас {new_v}%)" if new_v is not None else ""))
                return True
            if re.search(r"\bна\s+\d{1,3}\b", t) and re.search(r"\b(?:громче|погромче|прибав\w*|увелич\w*)\b", t):
                new_v = change_system_volume(val)
                log(f"Громкость увеличена на {val}%" + (f" (сейчас {new_v}%)" if new_v is not None else ""))
                return True

            app = match_by_aliases(t, APPS_DB)
            if app and app[1].get("process"):
                set_app_volume(app[1]["process"], val)
                log(f"Громкость {app[0]}: {val}%")
            else:
                set_system_volume(val)
                log(f"Системная громкость: {val}%")
            return True

        if re.search(r"\b(?:максимум|максимальн\w*|на\s+всю|сотк\w*|сто)\b", t):
            set_system_volume(100)
            log("Громкость: 100%")
            return True
        if re.search(r"\b(?:минимум|минимальн\w*|ноль|нуль)\b", t):
            set_system_volume(0)
            log("Громкость: 0%")
            return True

        if re.search(r"\b(?:погромче|громче|прибав\w*|увелич\w*|выше)\b", t):
            new_v = change_system_volume(step)
            log("Громкость увеличена" + (f" ({new_v}%)" if new_v is not None else ""))
            return True
        if re.search(r"\b(?:потише|тише|убав\w*|уменьш\w*|ниже)\b", t):
            new_v = change_system_volume(-step)
            log("Громкость уменьшена" + (f" ({new_v}%)" if new_v is not None else ""))
            return True

        if re.search(r"\b(?:включ\w*|верн\w*)\s+звук\w*\b", t):
            set_mute_state(False)
            log("Звук включён")
            return True
        if re.search(OFF, t) or re.search(r"\b(?:мут|без\s+звука)\b", t):
            set_mute_state(True)
            log("Звук выключен")
            return True

    # 9. Управление окнами и медиа
    if re.search(r"\bсверн\w*\s+вс[её]\b|\bрабочий стол\b", t):
        press_hotkey("windows+d")
        return True
    if re.search(r"\bзакро\w*\s+окн\w*\b|\bзакрой это\b", t):
        press_hotkey("alt+f4")
        return True
    if re.search(r"\bскриншот\b|\bснимок экрана\b", t):
        press_hotkey("windows+shift+s")
        return True
    if re.search(r"\b(?:следующ|дальше|переключ)\w*(?:\s+(?:трек|песн|музык)\w*)?\b", t):
        press_hotkey("next track")
        log("Следующий трек")
        return True
    if re.search(r"\b(?:предыдущ|прошл|назад)\w*(?:\s+(?:трек|песн|музык)\w*)?\b", t):
        press_hotkey("previous track")
        log("Предыдущий трек")
        return True
    if re.search(r"\bпауз\w*\b|\bпродолж\w*\b|\bиграй\b", t):
        press_hotkey("play/pause media")
        log("Пауза / Воспроизведение")
        return True

    # 10. Запуск ИЛИ Закрытие программ из APPS_DB
    is_close = bool(re.search(CLOSE_OR_OFF, t))
    app = match_by_aliases(t, APPS_DB)
    if app:
        app_key, app_data = app
        if is_close:
            proc = app_data.get("process", "")
            if proc:
                ok = kill_process_name(proc)
                log(f"Закрытие {app_key} ({proc}): {'успешно' if ok else 'процесс не найден'}")
                return True
        else:
            target = app_data.get("target", "")
            if target:
                launch_target(target)
                log(f"Запуск: {app_key}")
                return True

    return False


def handle(text: str) -> bool:
    t_norm = normalize(text, keep_colon=True)
    if not t_norm:
        return False
    if re.match(r"^(?:запиши|заметк|найди|найти|поищи|загугли|погугли|таймер|напомн)\b", t_norm):
        return handle_single_command(t_norm)
    parts = [p.strip() for p in re.split(r"\b(?:и|потом|затем|а также)\b", t_norm) if p.strip()]
    if len(parts) <= 1:
        return handle_single_command(t_norm)
    any_ok = False
    for part in parts:
        if handle_single_command(part):
            any_ok = True
            time.sleep(0.1)
    return any_ok or handle_single_command(t_norm)

# ---------------------------------------------------------------------------
# АУДИО ПОТОК И МОДЕЛЬ GIGAAM
# ---------------------------------------------------------------------------

model = None
recording = False
frames = []
audio_lock = threading.Lock()
processing_lock = threading.Lock()
processing = False
recorded_samples = 0
current_rms = 0.0
audio_stream = None
tray_icon = None

train_mode_callback = None


def create_tray_image(color: str):
    img = Image.new("RGBA", (64, 64), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)
    draw.ellipse((6, 6, 58, 58), fill=color, outline="#ffffff", width=3)
    draw.rectangle((26, 18, 38, 38), fill="#ffffff")
    draw.arc((20, 24, 44, 46), start=0, end=180, fill="#ffffff", width=3)
    draw.line((32, 46, 32, 52), fill="#ffffff", width=3)
    return img


def set_tray_state(state: str) -> None:
    colors = {
        "loading": "#f59e0b",
        "ready": "#10b981",
        "recording": "#ef4444",
        "busy": "#3b82f6",
    }
    titles = {
        "loading": "VoiceHelper: загрузка модели...",
        "ready": f"VoiceHelper v{APP_VERSION}: готов ({CONFIG.get('push_to_talk', 'f8').upper()})",
        "recording": "VoiceHelper: слушаю...",
        "busy": "VoiceHelper: распознаю...",
    }
    if tray_icon is not None:
        try:
            tray_icon.icon = create_tray_image(colors.get(state, "#10b981"))
            tray_icon.title = titles.get(state, "VoiceHelper")
        except Exception:
            pass
    if gui_app is not None:
        try:
            gui_app.update_status(state)
        except Exception:
            pass


def audio_callback(indata, frame_count, time_info, status):
    global recorded_samples, current_rms
    if len(indata) > 0:
        current_rms = float(np.sqrt(np.mean(np.square(indata[:, 0]))))
    with audio_lock:
        if recording:
            max_frames = SAMPLE_RATE * int(CONFIG.get("max_recording_seconds", 25))
            remaining = max_frames - recorded_samples
            if remaining > 0:
                chunk = indata[:remaining, 0].copy()
                frames.append(chunk)
                recorded_samples += len(chunk)


def process_audio(audio: np.ndarray) -> None:
    global processing, train_mode_callback
    set_tray_state("busy")
    if HAVE_PYCAW:
        try:
            comtypes.CoInitialize()
        except Exception:
            pass
    ok = False
    try:
        text = str(model.recognize(audio, sample_rate=SAMPLE_RATE)).strip()
        log(f"Услышал: {text!r}")
        if train_mode_callback is not None:
            cb = train_mode_callback
            train_mode_callback = None
            cb(normalize(text))
            ok = True
        else:
            ok = handle(text)
            if not ok:
                log("Команда не распознана")
    except Exception:
        logging.exception("Ошибка при распознавании")
    finally:
        if HAVE_PYCAW:
            try:
                comtypes.CoUninitialize()
            except Exception:
                pass
        with processing_lock:
            processing = False
        set_tray_state("ready")
        beep((1046, 90)) if ok else beep((300, 300))


def start_recording():
    global recording, frames, recorded_samples
    if model is None:
        return
    with processing_lock:
        if processing:
            return
    with audio_lock:
        if recording:
            return
        frames = []
        recorded_samples = 0
        recording = True
    set_tray_state("recording")


def stop_recording():
    global recording, processing
    with audio_lock:
        if not recording:
            return
        recording = False
        captured = list(frames)
        frames.clear()
    if not captured:
        set_tray_state("ready")
        return
    audio = np.concatenate(captured, axis=0)
    if len(audio) < int(SAMPLE_RATE * 0.25):
        set_tray_state("ready")
        beep((300, 200))
        return
    with processing_lock:
        processing = True
    threading.Thread(target=process_audio, args=(audio,), daemon=True).start()


def restart_audio_stream():
    global audio_stream
    if audio_stream is not None:
        try:
            audio_stream.stop()
            audio_stream.close()
        except Exception:
            pass
    dev = CONFIG.get("input_device", None)
    try:
        audio_stream = sd.InputStream(
            samplerate=SAMPLE_RATE,
            channels=1,
            dtype="float32",
            blocksize=2048,
            device=dev,
            callback=audio_callback,
        )
        audio_stream.start()
    except Exception as e:
        log(f"Ошибка открытия микрофона ({dev}): {e}")


def bind_hotkeys():
    keyboard.unhook_all()
    ptt = CONFIG.get("push_to_talk", "f8")
    try:
        keyboard.on_press_key(ptt, lambda _: start_recording())
        keyboard.on_release_key(ptt, lambda _: stop_recording())
    except Exception as e:
        log(f"Ошибка привязки клавиши {ptt}: {e}")


def load_model_worker():
    global model
    set_tray_state("loading")
    log(f"Загружаю модель из {MODEL_DIR}...")
    try:
        model_name = CONFIG.get("model_name", "gigaam-v3-e2e-rnnt")
        quant = CONFIG.get("quantization", "int8")
        if MODEL_DIR.exists() and any(MODEL_DIR.glob("*.onnx")):
            model = onnx_asr.load_model(model_name, quantization=quant, path=str(MODEL_DIR))
        else:
            model = onnx_asr.load_model(model_name, quantization=quant)
        restart_audio_stream()
        bind_hotkeys()
        set_tray_state("ready")
        log(f"Готово! Удерживайте {CONFIG.get('push_to_talk', 'f8').upper()} и говорите.")
        beep((880, 90), (1175, 110))
        if CONFIG.get("auto_check_updates", True):
            threading.Thread(target=check_github_update, kwargs={"silent": True}, daemon=True).start()
    except Exception as e:
        logging.exception("Не удалось загрузить модель")
        log(f"Критическая ошибка модели: {e}")

# ---------------------------------------------------------------------------
# ГРАФИЧЕСКИЙ ИНТЕРФЕЙС (СОВРЕМЕННЫЙ ТЁМНЫЙ МИНИМАЛИЗМ)
# ---------------------------------------------------------------------------

THEME = {
    "bg": "#111317",
    "surface": "#191c22",
    "surface_alt": "#22262f",
    "border": "#2b303b",
    "fg": "#f3f4f6",
    "fg_muted": "#9ca3af",
    "accent": "#3b82f6",
    "accent_hover": "#2563eb",
    "danger": "#ef4444",
    "success": "#10b981",
    "warning": "#f59e0b",
}


class VoiceHelperGUI:
    def __init__(self, root: tk.Tk):
        self.root = root
        self.root.title(f"VoiceHelper v{APP_VERSION}")
        self.root.geometry("920x650")
        self.root.minsize(850, 580)
        self.root.configure(bg=THEME["bg"])
        self.root.protocol("WM_DELETE_WINDOW", self._on_close_button)

        self._apply_dark_titlebar()
        self._setup_styles()
        self._build_ui()
        self._refresh_all_lists()
        self._poll_mic_level()

        if CONFIG.get("start_minimized", False):
            self.root.after(100, self.hide_to_tray)

    def _apply_dark_titlebar(self):
        try:
            self.root.update()
            hwnd = ctypes.windll.user32.GetParent(self.root.winfo_id())
            ctypes.windll.dwmapi.DwmSetWindowAttribute(hwnd, 20, ctypes.byref(ctypes.c_int(1)), 4)
        except Exception:
            pass

    def _setup_styles(self):
        style = ttk.Style()
        try:
            style.theme_use("clam")
        except Exception:
            pass

        style.configure(".", background=THEME["bg"], foreground=THEME["fg"], font=("Segoe UI", 10))
        style.configure("TFrame", background=THEME["bg"])
        style.configure("Card.TFrame", background=THEME["surface"])
        style.configure("TLabel", background=THEME["bg"], foreground=THEME["fg"], font=("Segoe UI", 10))
        style.configure("Card.TLabel", background=THEME["surface"], foreground=THEME["fg"], font=("Segoe UI", 10))
        style.configure("Muted.TLabel", background=THEME["surface"], foreground=THEME["fg_muted"], font=("Segoe UI", 9))
        style.configure("Title.TLabel", background=THEME["surface"], foreground=THEME["fg"], font=("Segoe UI", 11, "bold"))
        style.configure("Status.TLabel", background=THEME["bg"], foreground=THEME["fg"], font=("Segoe UI", 10, "bold"))

        # Плоские минималистичные кнопки
        style.configure(
            "TButton",
            background=THEME["surface_alt"],
            foreground=THEME["fg"],
            borderwidth=0,
            focuscolor="none",
            padding=[12, 6],
            font=("Segoe UI", 9, "bold"),
        )
        style.map("TButton", background=[("active", "#2f3542"), ("pressed", "#374151")])

        style.configure(
            "Accent.TButton",
            background=THEME["accent"],
            foreground="#ffffff",
            borderwidth=0,
            focuscolor="none",
            padding=[14, 7],
            font=("Segoe UI", 9, "bold"),
        )
        style.map("Accent.TButton", background=[("active", THEME["accent_hover"]), ("pressed", "#1d4ed8")])

        # Минималистичные вкладки
        style.configure("TNotebook", background=THEME["bg"], borderwidth=0, tabmargins=[0, 0, 0, 8])
        style.configure(
            "TNotebook.Tab",
            background=THEME["surface"],
            foreground=THEME["fg_muted"],
            padding=[16, 8],
            borderwidth=0,
            font=("Segoe UI", 9, "bold"),
        )
        style.map(
            "TNotebook.Tab",
            background=[("selected", THEME["accent"]), ("active", THEME["surface_alt"])],
            foreground=[("selected", "#ffffff"), ("active", THEME["fg"])],
        )

        # Поля ввода и выпадающие списки
        style.configure(
            "TEntry",
            fieldbackground=THEME["surface_alt"],
            foreground=THEME["fg"],
            insertcolor=THEME["fg"],
            bordercolor=THEME["border"],
            lightcolor=THEME["border"],
            darkcolor=THEME["border"],
            padding=[8, 6],
        )
        style.configure(
            "TCombobox",
            fieldbackground=THEME["surface_alt"],
            background=THEME["surface_alt"],
            foreground=THEME["fg"],
            arrowcolor=THEME["fg"],
            bordercolor=THEME["border"],
            padding=[8, 5],
        )
        style.map("TCombobox", fieldbackground=[("readonly", THEME["surface_alt"])], foreground=[("readonly", THEME["fg"])])

        style.configure(
            "TSpinbox",
            fieldbackground=THEME["surface_alt"],
            background=THEME["surface_alt"],
            foreground=THEME["fg"],
            arrowcolor=THEME["fg"],
            bordercolor=THEME["border"],
            padding=[6, 4],
        )

        style.configure("Card.TCheckbutton", background=THEME["surface"], foreground=THEME["fg"], font=("Segoe UI", 9))
        style.map("Card.TCheckbutton", background=[("active", THEME["surface"])])

        style.configure(
            "Horizontal.TProgressbar",
            troughcolor=THEME["surface_alt"],
            background=THEME["success"],
            borderwidth=0,
            thickness=6,
        )

    def _style_listbox(self, lb: tk.Listbox):
        lb.configure(
            bg=THEME["surface_alt"],
            fg=THEME["fg"],
            selectbackground=THEME["accent"],
            selectforeground="#ffffff",
            highlightthickness=1,
            highlightbackground=THEME["border"],
            highlightcolor=THEME["accent"],
            bd=0,
            relief="flat",
            activestyle="none",
            font=("Segoe UI", 10),
        )

    def _on_close_button(self):
        if CONFIG.get("close_to_tray", True):
            self.hide_to_tray()
        else:
            self.quit_application()

    def quit_application(self):
        try:
            if tray_icon:
                tray_icon.stop()
        except Exception:
            pass
        try:
            if audio_stream:
                audio_stream.stop()
                audio_stream.close()
        except Exception:
            pass
        self.root.destroy()
        os._exit(0)

    def hide_to_tray(self):
        self.root.withdraw()

    def show_from_tray(self):
        self.root.deiconify()
        self.root.state("normal")
        self.root.lift()
        self.root.focus_force()

    def show_timer_popup(self, title: str):
        win = tk.Toplevel(self.root)
        win.title("VoiceHelper — Таймер")
        win.geometry("380x170")
        win.configure(bg=THEME["surface"])
        win.attributes("-topmost", True)
        win.resizable(False, False)

        ttk.Label(win, text="ТАЙМЕР ЗАВЕРШЁН", font=("Segoe UI", 12, "bold"), foreground=THEME["danger"], background=THEME["surface"]).pack(pady=(18, 6))
        ttk.Label(win, text=title, font=("Segoe UI", 10), wraplength=340, justify="center", style="Card.TLabel").pack(pady=(0, 14))
        ttk.Button(win, text="Понятно", style="Accent.TButton", command=win.destroy).pack()

    def show_update_dialog(self, latest_tag: str, patch_notes: str, download_url: str, asset_name: str):
        win = tk.Toplevel(self.root)
        win.title(f"Обновление {latest_tag}")
        win.geometry("500x370")
        win.configure(bg=THEME["surface"])
        win.attributes("-topmost", True)

        ttk.Label(
            win,
            text=f"Доступна новая версия {latest_tag} (установлена {APP_VERSION})",
            style="Title.TLabel",
        ).pack(anchor="w", padx=16, pady=(14, 4))

        ttk.Label(win, text="Что нового в этом патче:", style="Muted.TLabel").pack(anchor="w", padx=16)

        notes_box = scrolledtext.ScrolledText(
            win, height=12, font=("Segoe UI", 9), wrap="word",
            bg=THEME["surface_alt"], fg=THEME["fg"], bd=0, highlightthickness=1, highlightbackground=THEME["border"]
        )
        notes_box.pack(fill="both", expand=True, padx=16, pady=8)
        notes_box.insert("1.0", patch_notes)
        notes_box.config(state="disabled")

        btn_row = ttk.Frame(win, style="Card.TFrame")
        btn_row.pack(fill="x", padx=16, pady=(4, 14))

        def _start_upd():
            win.destroy()
            threading.Thread(
                target=download_and_install_update,
                args=(download_url, asset_name),
                daemon=True,
            ).start()

        ttk.Button(btn_row, text="Скачать и установить", style="Accent.TButton", command=_start_upd).pack(side="left")
        ttk.Button(btn_row, text="Позже", command=win.destroy).pack(side="right")

    def open_bug_report_dialog(self):
        win = tk.Toplevel(self.root)
        win.title("Багрепорт / Предложить идею")
        win.geometry("540x470")
        win.configure(bg=THEME["surface"])
        win.attributes("-topmost", True)

        ttk.Label(win, text="Сообщить об ошибке или предложить идею", style="Title.TLabel").pack(anchor="w", padx=16, pady=(14, 4))
        ttk.Label(
            win,
            text="Лог распознавания и версия программы прикрепятся автоматически.\nНажмите кнопку ниже — откроется готовая форма на GitHub (нажмите «Submit new issue»).",
            style="Muted.TLabel",
        ).pack(anchor="w", padx=16, pady=(0, 10))

        type_row = ttk.Frame(win, style="Card.TFrame")
        type_row.pack(fill="x", padx=16, pady=(0, 8))
        ttk.Label(type_row, text="Тип:", style="Card.TLabel").pack(side="left")
        kind_var = tk.StringVar(value="Ошибка (Bug)")
        ttk.Combobox(type_row, textvariable=kind_var, state="readonly", width=26,
                     values=["Ошибка (Bug)", "Идея / Новая функция", "Проблема с распознаванием"]).pack(side="left", padx=8)

        ttk.Label(win, text="Краткий заголовок:", style="Card.TLabel").pack(anchor="w", padx=16)
        title_var = tk.StringVar()
        ttk.Entry(win, textvariable=title_var).pack(fill="x", padx=16, pady=(3, 10))

        ttk.Label(win, text="Подробное описание (что сказали / что произошло):", style="Card.TLabel").pack(anchor="w", padx=16)
        desc_box = scrolledtext.ScrolledText(
            win, height=8, font=("Segoe UI", 9), wrap="word",
            bg=THEME["surface_alt"], fg=THEME["fg"], insertbackground=THEME["fg"],
            bd=0, highlightthickness=1, highlightbackground=THEME["border"]
        )
        desc_box.pack(fill="both", expand=True, padx=16, pady=(3, 8))

        attach_log_var = tk.BooleanVar(value=True)
        ttk.Checkbutton(win, text="Прикрепить последние 25 строк журнала", variable=attach_log_var, style="Card.TCheckbutton").pack(anchor="w", padx=16, pady=(0, 10))

        def _send_to_github():
            repo = CONFIG.get("github_repo", "").strip()
            if not repo or "YOUR_GITHUB_USERNAME" in repo:
                messagebox.showwarning("Не указан репозиторий", "Сначала укажите репозиторий GitHub в Настройках!", parent=win)
                return

            raw_title = title_var.get().strip() or "Обратная связь по VoiceHelper"
            full_title = f"[{kind_var.get()}] {raw_title}"
            desc = desc_box.get("1.0", "end").strip() or "Без дополнительного описания."

            sys_info = (
                f"**Версия программы:** {APP_VERSION}\n"
                f"**Система:** {platform.system()} {platform.release()} ({platform.machine()})\n"
                f"**Аудиомодуль pycaw:** {'Да' if HAVE_PYCAW else 'Нет'}\n"
            )

            log_snippet = ""
            if attach_log_var.get():
                try:
                    lines = self.log_text.get("1.0", "end").strip().splitlines()[-25:]
                    if lines:
                        log_snippet = "\n\n### Журнал работы:\n```\n" + "\n".join(lines) + "\n```"
                except Exception:
                    pass

            body = f"### Описание:\n{desc}\n\n### Диагностика:\n{sys_info}{log_snippet}"
            issue_url = (
                f"https://github.com/{repo}/issues/new?"
                f"title={urllib.parse.quote(full_title)}&body={urllib.parse.quote(body)}"
            )
            webbrowser.open(issue_url)
            log("Открыта форма багрепорта на GitHub")
            win.destroy()

        btn_row = ttk.Frame(win, style="Card.TFrame")
        btn_row.pack(fill="x", padx=16, pady=(0, 14))
        ttk.Button(btn_row, text="Отправить на GitHub", style="Accent.TButton", command=_send_to_github).pack(side="left")
        ttk.Button(btn_row, text="Отмена", command=win.destroy).pack(side="right")

    def _build_ui(self):
        # Верхняя минималистичная шапка
        top_bar = ttk.Frame(self.root, padding=(16, 12, 16, 6))
        top_bar.pack(fill="x")

        self.status_dot = tk.Canvas(top_bar, width=12, height=12, bg=THEME["bg"], highlightthickness=0)
        self.status_dot.pack(side="left", padx=(0, 8))
        self.dot_id = self.status_dot.create_oval(1, 1, 11, 11, fill=THEME["warning"], outline="")

        self.status_lbl = ttk.Label(top_bar, text="Загрузка нейросети...", style="Status.TLabel")
        self.status_lbl.pack(side="left")

        ttk.Label(top_bar, text=f"v{APP_VERSION}", foreground=THEME["fg_muted"], font=("Segoe UI", 9, "bold")).pack(side="right", padx=(10, 0))
        ttk.Button(top_bar, text="Багрепорт", command=self.open_bug_report_dialog).pack(side="right")

        # Вкладки
        self.nb = ttk.Notebook(self.root)
        self.nb.pack(fill="both", expand=True, padx=16, pady=(4, 16))

        self.tab_main = ttk.Frame(self.nb)
        self.tab_apps = ttk.Frame(self.nb)
        self.tab_macros = ttk.Frame(self.nb)
        self.tab_scenarios = ttk.Frame(self.nb)
        self.tab_settings = ttk.Frame(self.nb)

        self.nb.add(self.tab_main, text="Главная")
        self.nb.add(self.tab_apps, text="Программы")
        self.nb.add(self.tab_macros, text="Действия")
        self.nb.add(self.tab_scenarios, text="Сценарии")
        self.nb.add(self.tab_settings, text="Настройки")

        self._build_tab_main()
        self._build_tab_apps()
        self._build_tab_macros()
        self._build_tab_scenarios()
        self._build_tab_settings()

    def _build_tab_main(self):
        card = ttk.Frame(self.tab_main, style="Card.TFrame", padding=14)
        card.pack(fill="x", pady=(0, 10))

        row1 = ttk.Frame(card, style="Card.TFrame")
        row1.pack(fill="x")

        ttk.Label(row1, text="Клавиша активации:", style="Card.TLabel").pack(side="left")
        self.ptt_var = tk.StringVar(value=CONFIG.get("push_to_talk", "f8").upper())
        ttk.Label(row1, textvariable=self.ptt_var, font=("Segoe UI", 10, "bold"), foreground=THEME["accent"], background=THEME["surface"]).pack(side="left", padx=8)
        self.btn_bind_ptt = ttk.Button(row1, text="Изменить", command=self._capture_ptt_key)
        self.btn_bind_ptt.pack(side="left", padx=4)

        self.btn_hold_test = ttk.Button(row1, text="Зажмите мышью для команды", style="Accent.TButton")
        self.btn_hold_test.pack(side="right")
        self.btn_hold_test.bind("<ButtonPress-1>", lambda _: start_recording())
        self.btn_hold_test.bind("<ButtonRelease-1>", lambda _: stop_recording())

        row2 = ttk.Frame(card, style="Card.TFrame")
        row2.pack(fill="x", pady=(10, 0))
        ttk.Label(row2, text="Уровень микрофона:", style="Muted.TLabel").pack(side="left", padx=(0, 10))
        self.mic_bar = ttk.Progressbar(row2, maximum=100)
        self.mic_bar.pack(side="left", fill="x", expand=True)

        # Журнал распознавания
        log_card = ttk.Frame(self.tab_main, style="Card.TFrame", padding=12)
        log_card.pack(fill="both", expand=True)

        hdr = ttk.Frame(log_card, style="Card.TFrame")
        hdr.pack(fill="x", pady=(0, 6))
        ttk.Label(hdr, text="Журнал распознавания", style="Title.TLabel").pack(side="left")
        ttk.Button(hdr, text="Очистить", command=self._clear_log).pack(side="right")

        log_wrap = ttk.Frame(log_card, style="Card.TFrame")
        log_wrap.pack(fill="both", expand=True)

        self.log_text = tk.Text(
            log_wrap, height=14, state="disabled", font=("Consolas", 9),
            bg="#0d0f12", fg="#e5e7eb", bd=0, highlightthickness=1, highlightbackground=THEME["border"], padx=8, pady=6
        )
        self.log_text.pack(side="left", fill="both", expand=True)
        sb = ttk.Scrollbar(log_wrap, command=self.log_text.yview)
        sb.pack(side="right", fill="y")
        self.log_text.config(yscrollcommand=sb.set)

        ttk.Label(
            log_card,
            text="Примеры: «тише / громче», «таймер на 10 мин», «переведи выделенное», «открой загрузки»",
            style="Muted.TLabel",
        ).pack(anchor="w", pady=(6, 0))

    def _build_tab_apps(self):
        left = ttk.Frame(self.tab_apps, style="Card.TFrame", padding=12)
        left.pack(side="left", fill="both", expand=True, padx=(0, 10))

        ttk.Label(left, text="Программы", style="Title.TLabel").pack(anchor="w", pady=(0, 6))
        self.apps_listbox = tk.Listbox(left)
        self._style_listbox(self.apps_listbox)
        self.apps_listbox.pack(fill="both", expand=True, pady=(0, 8))
        self.apps_listbox.bind("<<ListboxSelect>>", self._on_select_app)

        btn_row = ttk.Frame(left, style="Card.TFrame")
        btn_row.pack(fill="x")
        ttk.Button(btn_row, text="+ Новая", style="Accent.TButton", command=self._new_app_form).pack(side="left", padx=(0, 6))
        ttk.Button(btn_row, text="Удалить", command=self._delete_app).pack(side="left")

        right = ttk.Frame(self.tab_apps, style="Card.TFrame", padding=14)
        right.pack(side="right", fill="both", expand=True)

        ttk.Label(right, text="Параметры запуска и закрытия", style="Title.TLabel").pack(anchor="w", pady=(0, 10))

        ttk.Label(right, text="Захват из открытых окон:", style="Muted.TLabel").pack(anchor="w")
        win_row = ttk.Frame(right, style="Card.TFrame")
        win_row.pack(fill="x", pady=(3, 10))
        self.win_combo = ttk.Combobox(win_row, state="readonly", width=32)
        self.win_combo.pack(side="left", fill="x", expand=True, padx=(0, 6))
        self.win_combo.bind("<<ComboboxSelected>>", self._on_pick_running_window)
        ttk.Button(win_row, text="Обновить", command=self._refresh_running_windows).pack(side="right")
        self._running_windows_cache = []

        ttk.Label(right, text="Уникальный ключ (латиницей, например: obs):", style="Muted.TLabel").pack(anchor="w")
        self.app_key_var = tk.StringVar()
        ttk.Entry(right, textvariable=self.app_key_var).pack(fill="x", pady=(3, 8))

        ttk.Label(right, text="Голосовые названия через запятую:", style="Muted.TLabel").pack(anchor="w")
        alias_row = ttk.Frame(right, style="Card.TFrame")
        alias_row.pack(fill="x", pady=(3, 8))
        self.app_aliases_var = tk.StringVar()
        ttk.Entry(alias_row, textvariable=self.app_aliases_var).pack(side="left", fill="x", expand=True, padx=(0, 6))
        self.btn_train_app = ttk.Button(alias_row, text="Голосом", command=self._train_app_alias)
        self.btn_train_app.pack(side="right")

        ttk.Label(right, text="Путь к .exe, ссылка https:// или протокол:", style="Muted.TLabel").pack(anchor="w")
        path_row = ttk.Frame(right, style="Card.TFrame")
        path_row.pack(fill="x", pady=(3, 8))
        self.app_target_var = tk.StringVar()
        ttk.Entry(path_row, textvariable=self.app_target_var).pack(side="left", fill="x", expand=True, padx=(0, 6))
        ttk.Button(path_row, text="Обзор...", command=self._browse_exe).pack(side="right")

        ttk.Label(right, text="Имя процесса для закрытия (например: Discord.exe):", style="Muted.TLabel").pack(anchor="w")
        self.app_proc_var = tk.StringVar()
        ttk.Entry(right, textvariable=self.app_proc_var).pack(fill="x", pady=(3, 14))

        ttk.Button(right, text="Сохранить программу", style="Accent.TButton", command=self._save_app).pack(fill="x")

    def _build_tab_macros(self):
        left = ttk.Frame(self.tab_macros, style="Card.TFrame", padding=12)
        left.pack(side="left", fill="both", expand=True, padx=(0, 10))

        ttk.Label(left, text="Действия и клавиши", style="Title.TLabel").pack(anchor="w", pady=(0, 6))
        self.macros_listbox = tk.Listbox(left)
        self._style_listbox(self.macros_listbox)
        self.macros_listbox.pack(fill="both", expand=True, pady=(0, 8))
        self.macros_listbox.bind("<<ListboxSelect>>", self._on_select_macro)

        btn_row = ttk.Frame(left, style="Card.TFrame")
        btn_row.pack(fill="x")
        ttk.Button(btn_row, text="+ Новое", style="Accent.TButton", command=self._new_macro_form).pack(side="left", padx=(0, 6))
        ttk.Button(btn_row, text="Удалить", command=self._delete_macro).pack(side="left")

        right = ttk.Frame(self.tab_macros, style="Card.TFrame", padding=14)
        right.pack(side="right", fill="both", expand=True)

        ttk.Label(right, text="Настройка действия", style="Title.TLabel").pack(anchor="w", pady=(0, 10))

        ttk.Label(right, text="Название действия:", style="Muted.TLabel").pack(anchor="w")
        self.macro_name_var = tk.StringVar()
        ttk.Entry(right, textvariable=self.macro_name_var).pack(fill="x", pady=(3, 8))

        ttk.Label(right, text="Голосовые фразы через запятую:", style="Muted.TLabel").pack(anchor="w")
        m_alias_row = ttk.Frame(right, style="Card.TFrame")
        m_alias_row.pack(fill="x", pady=(3, 8))
        self.macro_aliases_var = tk.StringVar()
        ttk.Entry(m_alias_row, textvariable=self.macro_aliases_var).pack(side="left", fill="x", expand=True, padx=(0, 6))
        ttk.Button(m_alias_row, text="Голосом", command=self._train_macro_alias).pack(side="right")

        ttk.Label(right, text="Тип (hotkey — клавиши | text — ввод текста | command — CMD):", style="Muted.TLabel").pack(anchor="w")
        self.macro_type_var = tk.StringVar(value="hotkey")
        ttk.Combobox(right, textvariable=self.macro_type_var, state="readonly", values=["hotkey", "text", "command"]).pack(fill="x", pady=(3, 8))

        ttk.Label(right, text="Значение (например: ctrl+shift+m или shutdown /s /t 30):", style="Muted.TLabel").pack(anchor="w")
        val_row = ttk.Frame(right, style="Card.TFrame")
        val_row.pack(fill="x", pady=(3, 14))
        self.macro_val_var = tk.StringVar()
        ttk.Entry(val_row, textvariable=self.macro_val_var).pack(side="left", fill="x", expand=True, padx=(0, 6))
        self.btn_rec_hotkey = ttk.Button(val_row, text="Записать", command=self._capture_macro_hotkey)
        self.btn_rec_hotkey.pack(side="right")

        ttk.Button(right, text="Сохранить действие", style="Accent.TButton", command=self._save_macro).pack(fill="x")

    def _build_tab_scenarios(self):
        left = ttk.Frame(self.tab_scenarios, style="Card.TFrame", padding=12)
        left.pack(side="left", fill="both", expand=True, padx=(0, 10))

        ttk.Label(left, text="Сценарии", style="Title.TLabel").pack(anchor="w", pady=(0, 6))
        self.scen_listbox = tk.Listbox(left)
        self._style_listbox(self.scen_listbox)
        self.scen_listbox.pack(fill="both", expand=True, pady=(0, 8))
        self.scen_listbox.bind("<<ListboxSelect>>", self._on_select_scenario)

        btn_row = ttk.Frame(left, style="Card.TFrame")
        btn_row.pack(fill="x")
        ttk.Button(btn_row, text="+ Новый", style="Accent.TButton", command=self._new_scenario_form).pack(side="left", padx=(0, 6))
        ttk.Button(btn_row, text="Удалить", command=self._delete_scenario).pack(side="left")

        right = ttk.Frame(self.tab_scenarios, style="Card.TFrame", padding=14)
        right.pack(side="right", fill="both", expand=True)

        ttk.Label(right, text="Конструктор шагов", style="Title.TLabel").pack(anchor="w", pady=(0, 8))

        ttk.Label(right, text="Название сценария:", style="Muted.TLabel").pack(anchor="w")
        self.scen_name_var = tk.StringVar()
        ttk.Entry(right, textvariable=self.scen_name_var).pack(fill="x", pady=(3, 6))

        ttk.Label(right, text="Фразы запуска (через запятую):", style="Muted.TLabel").pack(anchor="w")
        self.scen_aliases_var = tk.StringVar()
        ttk.Entry(right, textvariable=self.scen_aliases_var).pack(fill="x", pady=(3, 8))

        ttk.Label(right, text="Шаги выполнения:", style="Muted.TLabel").pack(anchor="w")
        self.scen_steps_box = tk.Listbox(right, height=7)
        self._style_listbox(self.scen_steps_box)
        self.scen_steps_box.pack(fill="both", expand=True, pady=(3, 8))

        add_step_row = ttk.Frame(right, style="Card.TFrame")
        add_step_row.pack(fill="x", pady=(0, 10))
        self.step_type_var = tk.StringVar(value="app_open")
        ttk.Combobox(add_step_row, textvariable=self.step_type_var, state="readonly", width=12,
                     values=["app_open", "app_close", "volume", "hotkey", "url", "delay"]).pack(side="left", padx=(0, 4))
        self.step_val_var = tk.StringVar()
        ttk.Entry(add_step_row, textvariable=self.step_val_var).pack(side="left", fill="x", expand=True, padx=(0, 4))
        ttk.Button(add_step_row, text="+", width=3, command=self._add_scenario_step).pack(side="left", padx=(0, 4))
        ttk.Button(add_step_row, text="-", width=3, command=self._del_scenario_step).pack(side="left")

        ttk.Button(right, text="Сохранить сценарий", style="Accent.TButton", command=self._save_scenario).pack(fill="x")

    def _build_tab_settings(self):
        frm = ttk.Frame(self.tab_settings, style="Card.TFrame", padding=14)
        frm.pack(fill="x", pady=(0, 10))

        ttk.Label(frm, text="Звук и поведение окна", style="Title.TLabel").grid(row=0, column=0, columnspan=2, sticky="w", pady=(0, 8))

        ttk.Label(frm, text="Микрофон:", style="Muted.TLabel").grid(row=1, column=0, sticky="w", pady=4)
        self.mic_combo = ttk.Combobox(frm, state="readonly", width=52)
        self.mic_combo.grid(row=1, column=1, sticky="w", padx=10, pady=4)
        self._populate_mics()

        ttk.Label(frm, text="Поисковик (URL с {}):", style="Muted.TLabel").grid(row=2, column=0, sticky="w", pady=4)
        self.search_url_var = tk.StringVar(value=CONFIG.get("search_url", "https://yandex.ru/search/?text={}"))
        ttk.Entry(frm, textvariable=self.search_url_var, width=55).grid(row=2, column=1, sticky="w", padx=10, pady=4)

        ttk.Label(frm, text="Шаг громкости (%):", style="Muted.TLabel").grid(row=3, column=0, sticky="w", pady=4)
        self.vol_step_var = tk.IntVar(value=int(CONFIG.get("volume_step", 10)))
        ttk.Spinbox(frm, from_=1, to=50, textvariable=self.vol_step_var, width=10).grid(row=3, column=1, sticky="w", padx=10, pady=4)

        self.beeps_var = tk.BooleanVar(value=bool(CONFIG.get("enable_beeps", True)))
        ttk.Checkbutton(frm, text="Звуковые сигналы при распознавании", variable=self.beeps_var, style="Card.TCheckbutton").grid(row=4, column=0, columnspan=2, sticky="w", pady=3)

        self.close_to_tray_var = tk.BooleanVar(value=bool(CONFIG.get("close_to_tray", True)))
        ttk.Checkbutton(frm, text="Сворачивать в трей при нажатии на крестик (Х) вместо выхода", variable=self.close_to_tray_var, style="Card.TCheckbutton").grid(row=5, column=0, columnspan=2, sticky="w", pady=3)

        self.minimized_var = tk.BooleanVar(value=bool(CONFIG.get("start_minimized", False)))
        ttk.Checkbutton(frm, text="Запускать программу свёрнутой в трей", variable=self.minimized_var, style="Card.TCheckbutton").grid(row=6, column=0, columnspan=2, sticky="w", pady=3)

        self.autostart_var = tk.BooleanVar(value=is_autostart_enabled())
        ttk.Checkbutton(frm, text="Запускать вместе с Windows (автозагрузка)", variable=self.autostart_var, style="Card.TCheckbutton").grid(row=7, column=0, columnspan=2, sticky="w", pady=3)

        upd_frm = ttk.Frame(self.tab_settings, style="Card.TFrame", padding=14)
        upd_frm.pack(fill="x", pady=(0, 10))

        ttk.Label(upd_frm, text="Обновления и багрепорты (GitHub)", style="Title.TLabel").grid(row=0, column=0, columnspan=3, sticky="w", pady=(0, 8))

        ttk.Label(upd_frm, text="Репозиторий (Логин/Имя):", style="Muted.TLabel").grid(row=1, column=0, sticky="w", pady=4)
        self.github_repo_var = tk.StringVar(value=CONFIG.get("github_repo", DEFAULT_GITHUB_REPO))
        ttk.Entry(upd_frm, textvariable=self.github_repo_var, width=36).grid(row=1, column=1, sticky="w", padx=10, pady=4)
        ttk.Button(
            upd_frm,
            text="Проверить обновления",
            command=lambda: threading.Thread(target=check_github_update, kwargs={"silent": False}, daemon=True).start(),
        ).grid(row=1, column=2, padx=4)

        self.auto_upd_var = tk.BooleanVar(value=bool(CONFIG.get("auto_check_updates", True)))
        ttk.Checkbutton(upd_frm, text="Автоматически проверять обновления при запуске", variable=self.auto_upd_var, style="Card.TCheckbutton").grid(row=2, column=0, columnspan=3, sticky="w", pady=3)

        ttk.Button(self.tab_settings, text="Сохранить настройки", style="Accent.TButton", command=self._save_settings).pack(anchor="w")

    def update_status(self, state: str):
        mapping = {
            "loading": (THEME["warning"], "Загрузка нейросети..."),
            "ready": (THEME["success"], f"Готов к работе (зажмите {CONFIG.get('push_to_talk', 'f8').upper()})"),
            "recording": (THEME["danger"], "Слушаю команду..."),
            "busy": (THEME["accent"], "Распознаю речь..."),
        }
        color, text = mapping.get(state, (THEME["success"], "Готов"))
        self.root.after(0, lambda: (self.status_dot.itemconfig(self.dot_id, fill=color), self.status_lbl.config(text=text)))

    def append_log(self, line: str):
        def _ins():
            self.log_text.config(state="normal")
            self.log_text.insert("end", line + "\n")
            self.log_text.see("end")
            self.log_text.config(state="disabled")
        self.root.after(0, _ins)

    def _clear_log(self):
        self.log_text.config(state="normal")
        self.log_text.delete("1.0", "end")
        self.log_text.config(state="disabled")

    def _poll_mic_level(self):
        lvl = min(100, int(current_rms * 800))
        self.mic_bar["value"] = lvl
        self.root.after(80, self._poll_mic_level)

    def _capture_ptt_key(self):
        self.btn_bind_ptt.config(text="Нажмите...")
        def _wait():
            event = keyboard.read_event(suppress=False)
            while event.event_type != "down":
                event = keyboard.read_event(suppress=False)
            key_name = event.name.lower()
            CONFIG["push_to_talk"] = key_name
            save_json_file(CONFIG_PATH, CONFIG)
            bind_hotkeys()
            self.root.after(0, lambda: (
                self.ptt_var.set(key_name.upper()),
                self.btn_bind_ptt.config(text="Изменить"),
                self.update_status("ready"),
            ))
        threading.Thread(target=_wait, daemon=True).start()

    def _refresh_all_lists(self):
        self.apps_listbox.delete(0, "end")
        for k in APPS_DB:
            self.apps_listbox.insert("end", k)
        self.macros_listbox.delete(0, "end")
        for k in MACROS_DB:
            self.macros_listbox.insert("end", k)
        self.scen_listbox.delete(0, "end")
        for k in SCENARIOS_DB:
            self.scen_listbox.insert("end", k)
        self._refresh_running_windows()

    def _refresh_running_windows(self):
        self._running_windows_cache = get_running_windows()
        self.win_combo["values"] = [f"{w['title']} ({w['process']})" for w in self._running_windows_cache]

    def _on_pick_running_window(self, _evt=None):
        idx = self.win_combo.current()
        if 0 <= idx < len(self._running_windows_cache):
            w = self._running_windows_cache[idx]
            stem = Path(w["process"]).stem.lower()
            self.app_key_var.set(stem)
            self.app_target_var.set(w["path"])
            self.app_proc_var.set(w["process"])
            if not self.app_aliases_var.get().strip():
                self.app_aliases_var.set(stem)

    def _on_select_app(self, _evt=None):
        sel = self.apps_listbox.curselection()
        if not sel:
            return
        key = self.apps_listbox.get(sel[0])
        data = APPS_DB.get(key, {})
        self.app_key_var.set(key)
        self.app_aliases_var.set(", ".join(data.get("aliases", [])))
        self.app_target_var.set(data.get("target", ""))
        self.app_proc_var.set(data.get("process", ""))

    def _new_app_form(self):
        self.apps_listbox.selection_clear(0, "end")
        self.app_key_var.set("")
        self.app_aliases_var.set("")
        self.app_target_var.set("")
        self.app_proc_var.set("")

    def _browse_exe(self):
        path = filedialog.askopenfilename(title="Выберите программу (.exe)", filetypes=[("Программы", "*.exe"), ("Все файлы", "*.*")])
        if path:
            self.app_target_var.set(path)
            proc = os.path.basename(path)
            self.app_proc_var.set(proc)
            if not self.app_key_var.get().strip():
                self.app_key_var.set(Path(proc).stem.lower())

    def _train_app_alias(self):
        global train_mode_callback
        messagebox.showinfo("Обучение голосом", f"Нажмите ОК, затем зажмите {CONFIG.get('push_to_talk', 'f8').upper()} и произнесите только название программы.")
        def _on_heard(phrase: str):
            if phrase:
                cur = [x.strip() for x in self.app_aliases_var.get().split(",") if x.strip()]
                if phrase not in cur:
                    cur.append(phrase)
                self.root.after(0, lambda: self.app_aliases_var.set(", ".join(cur)))
        train_mode_callback = _on_heard

    def _save_app(self):
        key = self.app_key_var.get().strip().lower()
        if not key:
            messagebox.showwarning("Ошибка", "Укажите уникальный ключ программы.")
            return
        aliases = [a.strip().lower() for a in self.app_aliases_var.get().split(",") if a.strip()]
        if not aliases:
            aliases = [key]
        APPS_DB[key] = {
            "aliases": aliases,
            "target": self.app_target_var.get().strip(),
            "process": self.app_proc_var.get().strip(),
        }
        save_json_file(APPS_PATH, APPS_DB)
        self._refresh_all_lists()
        log(f"Программа '{key}' сохранена")

    def _delete_app(self):
        sel = self.apps_listbox.curselection()
        if not sel:
            return
        key = self.apps_listbox.get(sel[0])
        if key in APPS_DB:
            del APPS_DB[key]
            save_json_file(APPS_PATH, APPS_DB)
            self._new_app_form()
            self._refresh_all_lists()

    def _on_select_macro(self, _evt=None):
        sel = self.macros_listbox.curselection()
        if not sel:
            return
        key = self.macros_listbox.get(sel[0])
        data = MACROS_DB.get(key, {})
        self.macro_name_var.set(key)
        self.macro_aliases_var.set(", ".join(data.get("aliases", [])))
        self.macro_type_var.set(data.get("action_type", "hotkey"))
        self.macro_val_var.set(data.get("value", ""))

    def _new_macro_form(self):
        self.macros_listbox.selection_clear(0, "end")
        self.macro_name_var.set("")
        self.macro_aliases_var.set("")
        self.macro_type_var.set("hotkey")
        self.macro_val_var.set("")

    def _train_macro_alias(self):
        global train_mode_callback
        messagebox.showinfo("Обучение голосом", f"Нажмите ОК, затем зажмите {CONFIG.get('push_to_talk', 'f8').upper()} и произнесите голосовую команду.")
        def _on_heard(phrase: str):
            if phrase:
                cur = [x.strip() for x in self.macro_aliases_var.get().split(",") if x.strip()]
                if phrase not in cur:
                    cur.append(phrase)
                self.root.after(0, lambda: self.macro_aliases_var.set(", ".join(cur)))
        train_mode_callback = _on_heard

    def _capture_macro_hotkey(self):
        self.btn_rec_hotkey.config(text="Нажмите...")
        def _rec():
            hotkey = keyboard.read_hotkey(suppress=False)
            self.root.after(0, lambda: (
                self.macro_val_var.set(hotkey),
                self.btn_rec_hotkey.config(text="Записать"),
            ))
        threading.Thread(target=_rec, daemon=True).start()

    def _save_macro(self):
        name = self.macro_name_var.get().strip().lower()
        if not name:
            messagebox.showwarning("Ошибка", "Введите название действия.")
            return
        aliases = [a.strip().lower() for a in self.macro_aliases_var.get().split(",") if a.strip()] or [name]
        MACROS_DB[name] = {
            "aliases": aliases,
            "action_type": self.macro_type_var.get(),
            "value": self.macro_val_var.get().strip(),
        }
        save_json_file(MACROS_PATH, MACROS_DB)
        self._refresh_all_lists()
        log(f"Действие '{name}' сохранено")

    def _delete_macro(self):
        sel = self.macros_listbox.curselection()
        if not sel:
            return
        key = self.macros_listbox.get(sel[0])
        if key in MACROS_DB:
            del MACROS_DB[key]
            save_json_file(MACROS_PATH, MACROS_DB)
            self._new_macro_form()
            self._refresh_all_lists()

    def _on_select_scenario(self, _evt=None):
        sel = self.scen_listbox.curselection()
        if not sel:
            return
        key = self.scen_listbox.get(sel[0])
        data = SCENARIOS_DB.get(key, {})
        self.scen_name_var.set(key)
        self.scen_aliases_var.set(", ".join(data.get("aliases", [])))
        self.scen_steps_box.delete(0, "end")
        for st in data.get("steps", []):
            self.scen_steps_box.insert("end", f"{st.get('type')}: {st.get('value')}")

    def _new_scenario_form(self):
        self.scen_listbox.selection_clear(0, "end")
        self.scen_name_var.set("")
        self.scen_aliases_var.set("")
        self.scen_steps_box.delete(0, "end")

    def _add_scenario_step(self):
        st = self.step_type_var.get().strip()
        val = self.step_val_var.get().strip()
        if st and val:
            self.scen_steps_box.insert("end", f"{st}: {val}")
            self.step_val_var.set("")

    def _del_scenario_step(self):
        sel = self.scen_steps_box.curselection()
        if sel:
            self.scen_steps_box.delete(sel[0])

    def _save_scenario(self):
        name = self.scen_name_var.get().strip().lower()
        if not name:
            return
        aliases = [a.strip().lower() for a in self.scen_aliases_var.get().split(",") if a.strip()] or [name]
        steps = []
        for i in range(self.scen_steps_box.size()):
            raw = self.scen_steps_box.get(i)
            if ":" in raw:
                t_part, v_part = raw.split(":", 1)
                steps.append({"type": t_part.strip(), "value": v_part.strip()})
        SCENARIOS_DB[name] = {"aliases": aliases, "steps": steps}
        save_json_file(SCENARIOS_PATH, SCENARIOS_DB)
        self._refresh_all_lists()
        log(f"Сценарий '{name}' сохранён")

    def _delete_scenario(self):
        sel = self.scen_listbox.curselection()
        if not sel:
            return
        key = self.scen_listbox.get(sel[0])
        if key in SCENARIOS_DB:
            del SCENARIOS_DB[key]
            save_json_file(SCENARIOS_PATH, SCENARIOS_DB)
            self._new_scenario_form()
            self._refresh_all_lists()

    def _populate_mics(self):
        self._mic_indices = [None]
        names = ["По умолчанию (системный микрофон Windows)"]
        try:
            for idx, dev in enumerate(sd.query_devices()):
                if dev.get("max_input_channels", 0) > 0:
                    self._mic_indices.append(idx)
                    names.append(f"[{idx}] {dev['name']}")
        except Exception:
            pass
        self.mic_combo["values"] = names
        cur_dev = CONFIG.get("input_device", None)
        if cur_dev in self._mic_indices:
            self.mic_combo.current(self._mic_indices.index(cur_dev))
        else:
            self.mic_combo.current(0)

    def _save_settings(self):
        idx = self.mic_combo.current()
        CONFIG["input_device"] = self._mic_indices[idx] if 0 <= idx < len(self._mic_indices) else None
        CONFIG["search_url"] = self.search_url_var.get().strip() or "https://yandex.ru/search/?text={}"
        CONFIG["volume_step"] = int(self.vol_step_var.get())
        CONFIG["enable_beeps"] = bool(self.beeps_var.get())
        CONFIG["close_to_tray"] = bool(self.close_to_tray_var.get())
        CONFIG["start_minimized"] = bool(self.minimized_var.get())
        CONFIG["github_repo"] = self.github_repo_var.get().strip()
        CONFIG["auto_check_updates"] = bool(self.auto_upd_var.get())
        save_json_file(CONFIG_PATH, CONFIG)
        set_autostart(bool(self.autostart_var.get()))
        restart_audio_stream()
        log("Настройки сохранены и применены")
        messagebox.showinfo("Готово", "Настройки успешно сохранены!")

# ---------------------------------------------------------------------------
# СИСТЕМНЫЙ ТРЕЙ И ЗАПУСК
# ---------------------------------------------------------------------------

def run_tray(root: tk.Tk):
    global tray_icon

    def on_open(_icon=None, _item=None):
        if gui_app:
            root.after(0, gui_app.show_from_tray)

    def on_quit(_icon=None, _item=None):
        if gui_app:
            root.after(0, gui_app.quit_application)
        else:
            os._exit(0)

    menu = pystray.Menu(
        pystray.MenuItem("Открыть панель управления", on_open, default=True),
        pystray.MenuItem("Открыть папку программы", lambda: os.startfile(str(BASE_DIR))),
        pystray.MenuItem("Выход", on_quit),
    )
    tray_icon = pystray.Icon("VoiceHelper", create_tray_image("#f59e0b"), "VoiceHelper", menu)
    tray_icon.run()


def main():
    global gui_app
    root = tk.Tk()
    gui_app = VoiceHelperGUI(root)

    threading.Thread(target=run_tray, args=(root,), daemon=True).start()
    threading.Thread(target=load_model_worker, daemon=True).start()

    root.mainloop()


if __name__ == "__main__":
    main()
