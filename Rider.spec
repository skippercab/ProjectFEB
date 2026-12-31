# -*- mode: python ; coding: utf-8 -*-
# PyInstaller spec for Rider.app — self-contained macOS bundle
import json
import os
from pathlib import Path

project_dir = Path(SPECPATH)
src_dir = project_dir / 'src'
build_venv = project_dir / '.venv_build'
site_packages = build_venv / 'lib' / 'python3.12' / 'site-packages'

# ── Config shipped with the app ───────────────────────────────────────────────
# Never bundle config/settings.json (it holds the builder's Planning Center login) or anyone's saved
# folder choices. Only the shared stem names go out; each user enters their own login in Settings.
clean_config = Path(workpath) / 'clean_config'
clean_config.mkdir(parents=True, exist_ok=True)
_saved = json.loads((project_dir / 'config' / 'preferences.json').read_text())
(clean_config / 'preferences.json').write_text(
    json.dumps({'stem_type_overrides': _saved.get('stem_type_overrides', {})}, indent=2))

# ── Data files bundled into the app ──────────────────────────────────────────
datas = [
    # CustomTkinter UI assets (themes, images, fonts)
    (str(site_packages / 'customtkinter'), 'customtkinter'),
    # App assets
    (str(project_dir / 'img'), 'img'),
    (str(project_dir / 'font'), 'font'),
    (str(clean_config / 'preferences.json'), 'config'),
    (str(project_dir / 'template'), 'template'),
    (str(project_dir / 'src' / 'projectfeb' / 'data'), 'projectfeb/data'),
]

# ── Hidden imports that PyInstaller misses via static analysis ────────────────
hiddenimports = [
    'customtkinter',
    'PIL._tkinter_finder',
    'PIL.ImageTk',
    'tkinter',
    'tkinter.ttk',
    'tkinter.filedialog',
    'tkinter.messagebox',
    '_tkinter',
    'cryptography',
    'cryptography.hazmat',
    'cryptography.hazmat.primitives',
    'cryptography.hazmat.backends',
    'cryptography.hazmat.backends.openssl',
    'cryptography.fernet',
    'lxml',
    'lxml.etree',
    'lxml._elementpath',
    'xmltodict',
    'loguru',
    'fuzzywuzzy',
    'Levenshtein',
    'pandas',
    'requests',
    'dotenv',
    'packaging',
    'packaging.version',
    'packaging.specifiers',
    'packaging.requirements',
]

a = Analysis(
    [str(src_dir / 'main.py')],
    pathex=[str(src_dir)],
    binaries=[],
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[str(project_dir / 'pyi_runtime_hook.py')],
    excludes=['faster_whisper', 'torch', 'torchaudio', 'numpy.testing', 'pytest'],
    noarchive=False,
    optimize=1,
)

pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name='Rider',
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=False,
    disable_windowed_traceback=False,
    codesign_identity=None,
    entitlements_file=None,
)

coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=False,
    upx_exclude=[],
    name='Rider',
)

app = BUNDLE(
    coll,
    name='Rider.app',
    icon=str(project_dir / 'img' / 'icon.icns'),
    bundle_identifier='com.projectfeb.rider',
    version='2.2.3',
    info_plist={
        'CFBundleName': 'Rider',
        'CFBundleDisplayName': 'Rider',
        'CFBundleShortVersionString': '2.2.3',
        'CFBundleVersion': '2.2.3',
        'NSHighResolutionCapable': True,
        'NSRequiresAquaSystemAppearance': False,
        'LSMinimumSystemVersion': '12.0',
        'NSHumanReadableCopyright': '© 2026 ProjectFEB',
        'LSApplicationCategoryType': 'public.app-category.music',
    },
)
