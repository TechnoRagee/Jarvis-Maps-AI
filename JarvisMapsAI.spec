# -*- mode: python ; coding: utf-8 -*-
import os
import sys
from PyInstaller.utils.hooks import collect_all

datas = [
    ('assets', 'assets'),
    ('ui/styles.qss', 'ui'),
    ('ui/map/map_template.html', 'ui/map'),
]
if os.path.exists('server_url.txt'):
    datas.append(('server_url.txt', '.'))
# Verified OSM admin boundaries (districts.geojson + manifest.json with source, download
# date and ODbL licence) from tools/fetch_admin_boundaries.py. Bundled for offline
# District lookup; the app reads them from <bundle>/boundaries/admin/<STATE>/.
for _state_dir in sorted(os.listdir(os.path.join('boundaries', 'admin'))) if os.path.isdir(os.path.join('boundaries', 'admin')) else []:
    _src = os.path.join('boundaries', 'admin', _state_dir)
    if os.path.isfile(os.path.join(_src, 'manifest.json')):
        datas.append((_src, os.path.join('boundaries', 'admin', _state_dir)))
# Cached OSM state outlines (boundaries/states/<CODE>.json, each marked verified with its OSM
# relation). Bundled so the installed app reads them locally instead of fetching them online
# every run, and so the PIN search can check offices against their state boundary.
_states_dir = os.path.join('boundaries', 'states')
if os.path.isdir(_states_dir):
    for _f in sorted(os.listdir(_states_dir)):
        if _f.lower().endswith('.json'):
            datas.append((os.path.join(_states_dir, _f), _states_dir))

binaries = []
hiddenimports = [
    'speech_recognition',
    'scipy.io.wavfile',
    'PIL',
    'PIL.Image',
    'PySide6.QtCore',
    'PySide6.QtGui',
    'PySide6.QtWidgets',
    'PySide6.QtSvg',
    'PySide6.QtWebChannel',
    'PySide6.QtWebEngineCore',
    'PySide6.QtWebEngineWidgets',
    'ui',
    'ui.theme',
    'ui.workers',
    'ui.main_window',
    'ui.map',
    'ui.map.map_widget',
    'ui.dialogs.startup_lock_dialog',
    'ui.widgets.boundary_tools_drawer',
    'ui.widgets.card',
    'ui.widgets.eta_badge',
    'ui.widgets.header_bar',
    'ui.widgets.log_drawer',
    'ui.widgets.multi_select',
    'ui.widgets.path_picker',
    'ui.widgets.sidebar',
    'ui.widgets.spinner',
    'ui.widgets.toast',
    'ui.tabs.amenity_finder_tab',
    'ui.tabs.area_explorer_tab',
    'ui.tabs.boundary_tracer_tab',
    'ui.tabs.boundary_validator_tab',
    'ui.tabs.bulk_runner_tab',
    'ui.tabs.coordinates_tab',
    'ui.tabs.history_tab',
    'ui.tabs.route_distance_tab',
    'shapely',
    'shapely.geometry',
    'shapely.ops',
    'shapely.validation',
    'pyproj',
    'fastkml',
    'certifi',
    'cryptography',
    'pandas',
    'openpyxl',
    'xlrd',
    'requests',
    'urllib3',
    'webdriver_manager',
    'sync_boundaries',
    'playwright_pipeline',
    'playwright',
    'playwright.sync_api',
    'automation.maps_bot',
    'utils.amenity_finder',
    'utils.area_boundary_validator',
    'utils.area_dedup',
    'utils.area_enrichment',
    'utils.area_explorer',
    'utils.area_identity',
    'utils.geo_cache',
    'utils.locality_resolver',
    'utils.pin_directory',
    'utils.pin_provenance',
    'utils.pin_search',
    'utils.pin_validation',
    'utils.boundary_extractor',
    'utils.bulk_runner',
    'utils.db_handler',
    'utils.excel_handler',
    'utils.export_security',
    'utils.geotiff_merger',
    'utils.google_maps_explorer',
    'utils.license_manager',
    'utils.qgis_exporter',
    'utils.route_distance',
    'utils.shortcut_helper',
    'utils.updater',
    'utils.voice_input',
]

for pkg in ('selenium', 'sounddevice', 'playwright', 'certifi', 'cryptography', 'pyproj', 'shapely'):
    try:
        tmp_ret = collect_all(pkg)
        datas += tmp_ret[0]
        binaries += tmp_ret[1]
        hiddenimports += tmp_ret[2]
    except Exception:
        pass

a = Analysis(
    ['app_qt.py'],
    pathex=['.'],
    binaries=binaries,
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[
        'torch', 'torchaudio', 'torchvision', 'segment_anything', 'sam_pipeline',
        'numba', 'llvmlite', 'ctranslate2', 'faster_whisper', 'av', 'sympy',
        'triton', 'sklearn', 'matplotlib', 'tensorflow', 'keras',
        'tkinter', '_tkinter',
        'PySide6.QtQml', 'PySide6.QtQuick', 'PySide6.QtSql', 'PySide6.QtTest',
    ],
    noarchive=False,
    optimize=0,
)

pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name='JarvisMapsAI',
    icon='assets/app_icon.ico',
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=False,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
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
    name='JarvisMapsAI',
)
