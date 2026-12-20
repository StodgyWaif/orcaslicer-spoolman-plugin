# /// script
# dependencies = []
# [tool.orcaslicer.plugin]
# name = "SpoolMan Importer"
# description = "Import filament presets from SpoolMan"
# author = ""
# version = "1.0.85"
# ///

from __future__ import annotations
from datetime import datetime
import json
import math
import re
import http.client
import urllib.parse
import webbrowser
from pathlib import Path
import orca
import os
import platform
import shutil
import traceback
import time
import socket
import ssl
import zipfile
import hashlib
import codecs
import encodings.idna


PLUGIN_DIR = Path(__file__).parent
GITHUB_OWNER = "StodgyWaif"
GITHUB_REPOSITORY = "orcaslicer-spoolman-plugin"
GITHUB_PROJECT_URL = "https://github.com/StodgyWaif/orcaslicer-spoolman-plugin"
GITHUB_RELEASES_URL = GITHUB_PROJECT_URL + "/releases"
GITHUB_DOCUMENTATION_URL = GITHUB_PROJECT_URL + "#readme"
GITHUB_BUG_REPORT_URL = GITHUB_PROJECT_URL + "/issues/new?labels=bug&template=bug_report.md"
GITHUB_FEATURE_REQUEST_URL = GITHUB_PROJECT_URL + "/issues/new?labels=enhancement&template=feature_request.md"
GITHUB_RELEASES_API = "/repos/" + GITHUB_OWNER + "/" + GITHUB_REPOSITORY + "/releases?per_page=30"
ORCASLICER_PLUGIN_HUB_URL = "https://cloud.orcaslicer.com"
UPDATE_CHECK_TIMEOUT_SECONDS = 10

PLUGIN_VERSION = "1.0.85"


def safe_nested_attribute(root, *names):
    """Return a nested attribute without requiring a newer Orca host API."""
    current = root
    for name in names:
        try:
            current = getattr(current, name)
        except Exception:
            return None
    return current


def normalized_host_app_info():
    """Read optional OrcaSlicer host information without blocking startup."""
    result = {
        "available": False,
        "version": "Unknown",
        "build": "",
        "channel": "",
        "language": "",
        "signed_in": None,
        "raw_type": "unavailable",
        "error": ""
    }
    app_info_function = safe_nested_attribute(orca, "host", "app_info")
    if not callable(app_info_function):
        return result
    try:
        raw = app_info_function()
        result["available"] = True
        result["raw_type"] = type(raw).__name__
        if isinstance(raw, dict):
            get_value = raw.get
        else:
            get_value = lambda key, default=None: getattr(raw, key, default)
        for target, candidates in {
            "version": ("version", "app_version", "orca_version"),
            "build": ("build", "build_number", "commit"),
            "channel": ("channel", "release_channel"),
            "language": ("language", "ui_language", "locale"),
            "signed_in": ("signed_in", "is_signed_in", "logged_in")
        }.items():
            for candidate in candidates:
                value = get_value(candidate, None)
                if value not in (None, ""):
                    result[target] = value
                    break
    except Exception as exc:
        result["error"] = sanitized_log_text(exc) if "sanitized_log_text" in globals() else str(exc)
    return result


def orca_host_capabilities():
    """Describe optional host integrations used or considered by the plugin."""
    reload_local = safe_nested_attribute(
        orca, "host", "preset", "bundles", "reload_local"
    )
    return {
        "pages": PAGES_BASE is not None if "PAGES_BASE" in globals() else False,
        "app_info": callable(safe_nested_attribute(orca, "host", "app_info")),
        "preset_bundle_reload": callable(reload_local),
        "ui_message": callable(safe_nested_attribute(orca, "host", "ui", "message")),
        "external_browser": callable(getattr(webbrowser, "open", None))
    }


def local_preset_bundle_information():
    """Return current reloadable local bundle IDs without caching them."""
    bundles = safe_nested_attribute(orca, "host", "preset", "bundles")
    list_ids = getattr(bundles, "list_ids", None) if bundles is not None else None
    reload_local = getattr(bundles, "reload_local", None) if bundles is not None else None
    result = {
        "available": callable(list_ids) and callable(reload_local),
        "bundle_ids": [],
        "error": ""
    }
    if not result["available"]:
        return result
    try:
        values = list_ids()
        if values is None:
            values = []
        result["bundle_ids"] = sorted(
            {str(value).strip() for value in values if str(value).strip()},
            key=str.lower
        )
    except Exception as exc:
        result["error"] = sanitized_log_text(exc) if "sanitized_log_text" in globals() else str(exc)
    return result


def reload_local_preset_bundle(bundle_id):
    """User-initiated reload of an existing Orca local preset bundle."""
    requested = str(bundle_id or "").strip()
    discovery = local_preset_bundle_information()
    if not discovery.get("available", False):
        return {
            "success": False,
            "status": "api_unavailable",
            "message": "This OrcaSlicer build does not expose local preset-bundle reload."
        }
    if discovery.get("error"):
        return {
            "success": False,
            "status": "discovery_failed",
            "message": "Local bundle IDs could not be read. " + discovery["error"]
        }
    if not requested:
        return {
            "success": False,
            "status": "not_selected",
            "message": "Select a local preset bundle before testing reload."
        }
    if requested not in discovery.get("bundle_ids", []):
        return {
            "success": False,
            "status": "unknown_bundle",
            "message": "The selected bundle is no longer available. Inspect bundles again."
        }
    try:
        reload_function = safe_nested_attribute(
            orca, "host", "preset", "bundles", "reload_local"
        )
        reload_function(requested)
        return {
            "success": True,
            "status": "reloaded",
            "bundle_id": requested,
            "message": (
                "OrcaSlicer reloaded local preset bundle '" + requested + "'. "
                "This test did not create, edit, or migrate any presets."
            )
        }
    except Exception as exc:
        return {
            "success": False,
            "status": "reload_failed",
            "bundle_id": requested,
            "message": "The local preset bundle could not be reloaded. " + sanitized_log_text(exc)
        }


def format_local_preset_bundle_report(discovery):
    lines = ["Local Preset Bundle Discovery", ""]
    if not discovery.get("available", False):
        lines.extend([
            "Reload API available: No",
            "",
            "This OrcaSlicer build cannot live-reload local preset bundles."
        ])
        return "\n".join(lines)
    lines.append("Reload API available: Yes")
    error = str(discovery.get("error", "") or "").strip()
    if error:
        lines.extend(["Discovery error: " + error, "", "No reload was attempted."])
        return "\n".join(lines)
    bundle_ids = discovery.get("bundle_ids", [])
    lines.append("Reloadable local bundles: " + str(len(bundle_ids)))
    if bundle_ids:
        lines.extend(["", "Bundle IDs:"])
        lines.extend("  - " + bundle_id for bundle_id in bundle_ids)
    else:
        lines.extend([
            "",
            "No reloadable local bundles were reported for the active OrcaSlicer user.",
            "The current SpoolMan Importer presets remain loose filament JSON files."
        ])
    lines.extend([
        "",
        "Discovery is read-only. No presets or settings were changed.",
        "Live reload will require a plugin-owned local bundle in a later release."
    ])
    return "\n".join(lines)


def plugin_environment_information():
    app_info = normalized_host_app_info()
    return {
        "orca": app_info,
        "capabilities": orca_host_capabilities(),
        "local_preset_bundles": local_preset_bundle_information(),
        "operating_system": platform.platform(),
        "system": platform.system(),
        "release": platform.release(),
        "architecture": platform.machine(),
        "python_version": platform.python_version(),
        "plugin_file": Path(__file__).name,
        "plugin_directory": str(PLUGIN_DIR)
    }


def default_orca_config_dir():
    """Find Orca's config directory for the running installation."""
    appdata = str(os.environ.get("APPDATA", "") or "").strip()
    if platform.system() == "Windows":
        if appdata:
            return Path(appdata) / "OrcaSlicer"
        # Preserve the existing Windows fallback.
        return Path.home() / "AppData" / "Roaming" / "OrcaSlicer"

    # Installed plugins normally live below <config>/orca_plugins/.
    for parent in PLUGIN_DIR.parents:
        if parent.name == "orca_plugins":
            return parent.parent

    system = platform.system()
    if system == "Darwin":
        return Path.home() / "Library" / "Application Support" / "OrcaSlicer"

    xdg = str(os.environ.get("XDG_CONFIG_HOME", "") or "").strip()
    if xdg:
        return Path(xdg) / "OrcaSlicer"
    # If the plugin was loaded outside its installed location, prefer
    # an existing Flatpak configuration over the native Linux default.
    flatpak = Path.home() / ".var" / "app" / "com.orcaslicer.OrcaSlicer" / "config" / "OrcaSlicer"
    native = Path.home() / ".config" / "OrcaSlicer"
    if flatpak.is_dir() and not native.is_dir():
        return flatpak
    return native


def default_orca_user_dir():

    return (
        default_orca_config_dir()
        /
        "user"
    )


def orca_user_profile_record(
    profile_dir
):

    profile_dir = Path(
        profile_dir
    )

    filament_dir = (
        profile_dir
        /
        "filament"
    )

    record = {
        "profile_dir":
            profile_dir,

        "profile_name":
            profile_dir.name,

        "filament_dir":
            filament_dir,

        "profile_exists":
            profile_dir.is_dir(),

        "filament_exists":
            filament_dir.is_dir(),

        "json_file_count":
            0,

        "latest_modified":
            0.0,

        "error":
            ""
    }

    if not filament_dir.is_dir():

        return record

    try:

        preset_paths = list(
            filament_dir.glob(
                "*.json"
            )
        )

        record["json_file_count"] = len(
            preset_paths
        )

        modified_times = []

        for preset_path in preset_paths:

            try:

                modified_times.append(
                    preset_path.stat().st_mtime
                )

            except Exception:

                continue

        if modified_times:

            record["latest_modified"] = max(
                modified_times
            )

        else:

            record["latest_modified"] = (
                filament_dir.stat().st_mtime
            )

    except Exception as exc:

        record["error"] = str(
            exc
        )

    return record


def discover_orca_user_profiles():

    user_dir = default_orca_user_dir()

    if not user_dir.is_dir():

        return []

    try:

        profile_dirs = [
            path
            for path in user_dir.iterdir()
            if path.is_dir()
        ]

    except Exception:

        return []

    profile_records = []

    for profile_dir in profile_dirs:

        record = orca_user_profile_record(
            profile_dir
        )

        if record.get(
            "filament_exists",
            False
        ):

            profile_records.append(
                record
            )

    profile_records.sort(
        key=lambda record: (
            -float(
                record.get(
                    "latest_modified",
                    0.0
                )
                or 0.0
            ),
            str(
                record.get(
                    "profile_name",
                    ""
                )
            ).lower()
        )
    )

    return profile_records


def paths_refer_to_same_location(
    first_path,
    second_path
):

    try:

        return (
            Path(
                first_path
            ).resolve()
            ==
            Path(
                second_path
            ).resolve()
        )

    except Exception:

        return (
            str(
                first_path
            ).strip().lower()
            ==
            str(
                second_path
            ).strip().lower()
        )


def detect_orca_filament_directory():

    profile_records = (
        discover_orca_user_profiles()
    )

    active_path = None

    resolution_result = globals().get(
        "LIVE_FILAMENT_DIR_RESULT"
    )

    if isinstance(
        resolution_result,
        dict
    ):

        active_path = (
            resolution_result.get(
                "path"
            )
        )

    active_record = None

    if active_path is not None:

        for record in profile_records:

            filament_dir = record.get(
                "filament_dir"
            )

            if filament_dir is None:

                continue

            if paths_refer_to_same_location(
                filament_dir,
                active_path
            ):

                active_record = record

                break

    if active_record is not None:

        return {
            "status":
                "active_found",

            "selected_path":
                active_record.get(
                    "filament_dir"
                ),

            "selected_profile":
                active_record,

            "candidates":
                profile_records,

            "message":
                (
                    "The active filament directory "
                    "was found among the detected "
                    "Orca user profiles."
                )
        }

    if len(profile_records) == 1:

        return {
            "status":
                "single_candidate",

            "selected_path":
                profile_records[0].get(
                    "filament_dir"
                ),

            "selected_profile":
                profile_records[0],

            "candidates":
                profile_records,

            "message":
                (
                    "Exactly one Orca user profile "
                    "with a filament directory was "
                    "detected."
                )
        }

    if len(profile_records) > 1:

        return {
            "status":
                "ambiguous",

            "selected_path":
                None,

            "selected_profile":
                None,

            "candidates":
                profile_records,

            "message":
                (
                    "Multiple Orca user profiles with "
                    "filament directories were detected. "
                    "A profile must be selected explicitly."
                )
        }

    return {
        "status":
            "not_found",

        "selected_path":
            None,

        "selected_profile":
            None,

        "candidates":
            [],

        "message":
            (
                "No Orca user profile containing a "
                "filament directory was detected."
            )
    }


def format_orca_profile_detection_report(
    detection
):

    lines = []

    lines.append(
        "Orca Profile Folder Detection"
    )

    lines.append(
        ""
    )

    lines.append(
        "Configuration directory:"
    )

    lines.append(
        "  "
        +
        str(
            default_orca_config_dir()
        )
    )

    lines.append(
        ""
    )

    lines.append(
        "Folder resolution status:"
    )

    lines.append(
        "  "
        +
        str(
            LIVE_FILAMENT_DIR_RESULT.get(
                "status",
                "unknown"
            )
        )
    )

    lines.append(
        "  "
        +
        str(
            LIVE_FILAMENT_DIR_RESULT.get(
                "message",
                ""
            )
        )
    )

    active_path = (
        active_orca_filament_directory()
    )

    lines.append(
        ""
    )

    lines.append(
        "Active plugin filament directory:"
    )

    if active_path is None:

        lines.append(
            "  Not configured"
        )

    else:

        lines.append(
            "  "
            +
            str(
                active_path
            )
        )

    lines.append(
        ""
    )

    lines.append(
        "Detection status: "
        +
        str(
            detection.get(
                "status",
                "unknown"
            )
        )
    )

    lines.append(
        str(
            detection.get(
                "message",
                ""
            )
        )
    )

    selected_path = detection.get(
        "selected_path"
    )

    if selected_path is not None:

        lines.append(
            ""
        )

        lines.append(
            "Suggested filament directory:"
        )

        lines.append(
            "  "
            +
            str(
                selected_path
            )
        )

    candidates = detection.get(
        "candidates",
        []
    )

    lines.append(
        ""
    )

    lines.append(
        "Detected profile folders: "
        +
        str(
            len(
                candidates
            )
        )
    )

    for record in candidates:

        lines.append(
            ""
        )

        lines.append(
            "Profile: "
            +
            str(
                record.get(
                    "profile_name",
                    ""
                )
            )
        )

        lines.append(
            "  Filament directory: "
            +
            str(
                record.get(
                    "filament_dir",
                    ""
                )
            )
        )

        lines.append(
            "  JSON presets: "
            +
            str(
                record.get(
                    "json_file_count",
                    0
                )
            )
        )

        error = str(
            record.get(
                "error",
                ""
            )
            or ""
        ).strip()

        if error:

            lines.append(
                "  Scan error: "
                +
                error
            )

    lines.append(
        ""
    )

    lines.append(
        "This was a read-only detection scan."
    )

    lines.append(
        "No Orca folders or files were changed."
    )

    return "\n".join(
        lines
    )


def validate_orca_filament_directory(
    folder_value,
    require_existing=True
):

    clean_value = str(
        folder_value
        or ""
    ).strip()

    if not clean_value:

        return {
            "valid":
                False,

            "path":
                None,

            "message":
                (
                    "An Orca filament directory "
                    "has not been selected."
                )
        }

    candidate_path = Path(
        clean_value
    ).expanduser()

    if require_existing:

        if not candidate_path.exists():

            return {
                "valid":
                    False,

                "path":
                    candidate_path,

                "message":
                    (
                        "The selected Orca filament "
                        "directory does not exist."
                    )
            }

        if not candidate_path.is_dir():

            return {
                "valid":
                    False,

                "path":
                    candidate_path,

                "message":
                    (
                        "The selected Orca filament "
                        "path is not a directory."
                    )
            }

    if candidate_path.name.lower() != "filament":

        return {
            "valid":
                False,

            "path":
                candidate_path,

            "message":
                (
                    "Select the Orca profile's "
                    "filament directory, not its "
                    "parent user-profile directory."
                )
        }

    profile_dir = candidate_path.parent

    if not profile_dir.name:

        return {
            "valid":
                False,

            "path":
                candidate_path,

            "message":
                (
                    "The selected filament directory "
                    "does not have a valid profile folder."
                )
        }

    return {
        "valid":
            True,

        "path":
            candidate_path,

        "profile_name":
            profile_dir.name,

        "message":
            (
                "The Orca filament directory "
                "passed validation."
            )
    }


def resolved_orca_filament_directory():

    settings = load_settings()

    saved_value = str(
        settings.get(
            "orca_filament_dir",
            ""
        )
        or ""
    ).strip()

    if saved_value:

        saved_validation = (
            validate_orca_filament_directory(
                saved_value,
                require_existing=True
            )
        )

        if saved_validation.get(
            "valid",
            False
        ):

            return {
                "status":
                    "saved",

                "path":
                    saved_validation.get(
                        "path"
                    ),

                "selected_profile":
                    saved_validation.get(
                        "profile_name",
                        ""
                    ),

                "candidates":
                    discover_orca_user_profiles(),

                "message":
                    (
                        "Using the Orca filament "
                        "directory saved in Settings."
                    )
            }

        return {
            "status":
                "saved_invalid",

            "path":
                None,

            "saved_path":
                Path(
                    saved_value
                ),

            "selected_profile":
                None,

            "candidates":
                discover_orca_user_profiles(),

            "message":
                (
                    "The saved Orca filament directory "
                    "is unavailable or invalid. Select "
                    "a valid folder in Settings."
                )
        }

    profile_records = (
        discover_orca_user_profiles()
    )

    if len(profile_records) == 1:

        selected_record = (
            profile_records[0]
        )

        return {
            "status":
                "single_detected",

            "path":
                selected_record.get(
                    "filament_dir"
                ),

            "selected_profile":
                selected_record.get(
                    "profile_name",
                    ""
                ),

            "candidates":
                profile_records,

            "message":
                (
                    "Exactly one Orca filament folder "
                    "was detected. It is being used for "
                    "this session. Save it in Settings "
                    "to make the selection explicit."
                )
        }

    if len(profile_records) > 1:

        return {
            "status":
                "selection_required",

            "path":
                None,

            "selected_profile":
                None,

            "candidates":
                profile_records,

            "message":
                (
                    "Multiple Orca filament folders were "
                    "detected. Select the correct folder "
                    "in Settings before importing."
                )
        }

    return {
        "status":
            "not_found",

        "path":
            None,

        "selected_profile":
            None,

        "candidates":
            [],

        "message":
            (
                "No Orca filament folder was detected. "
                "Enter the correct folder in Settings "
                "before importing."
            )
    }






# Persistent state is intentionally stored outside the replaceable plugin
# installation directory so Orca Cloud updates cannot remove user data.
PERSISTENT_DIR = (
    default_orca_config_dir()
    /
    "spoolman_importer"
)
SETTINGS_FILE = PERSISTENT_DIR / "spoolman_settings.json"
IMPORT_INDEX_FILE = PERSISTENT_DIR / "spoolman_import_index.json"
IMPORT_INDEX_BACKUP_DIR = PERSISTENT_DIR / "index_backups"
PRESET_BACKUP_DIR = PERSISTENT_DIR / "preset_backups"
PRESET_BACKUP_RETENTION = 50
PLUGIN_ERROR_LOG_FILE = PERSISTENT_DIR / "spoolman_plugin_errors.log"
PLUGIN_PREVIOUS_ERROR_LOG_FILE = PERSISTENT_DIR / "spoolman_plugin_errors.previous.log"
DIAGNOSTIC_EXPORT_DIR = PERSISTENT_DIR / "diagnostic_exports"
FULL_BACKUP_DIR = PERSISTENT_DIR / "full_backups"
PLUGIN_ICON_FILE = PERSISTENT_DIR / "spoolman_icon.svg"
MIGRATION_LOG_FILE = PERSISTENT_DIR / "storage_migration.log"

PERSISTENT_FILE_NAMES = (
    "spoolman_settings.json",
    "spoolman_import_index.json",
    "spoolman_plugin_errors.log",
    "spoolman_plugin_errors.previous.log",
)
PERSISTENT_DIRECTORY_NAMES = (
    "index_backups",
    "preset_backups",
    "diagnostic_exports",
    "full_backups",
)

def _atomic_copy_file(source_path, destination_path):
    destination_path.parent.mkdir(parents=True, exist_ok=True)
    temporary_path = destination_path.with_name(
        destination_path.name + ".migration.tmp"
    )
    shutil.copy2(source_path, temporary_path)
    os.replace(temporary_path, destination_path)

def _migration_log(message):
    try:
        PERSISTENT_DIR.mkdir(parents=True, exist_ok=True)
        with MIGRATION_LOG_FILE.open("a", encoding="utf-8") as stream:
            stream.write(
                datetime.now().isoformat(timespec="seconds")
                + " "
                + str(message)
                + "\n"
            )
    except Exception:
        pass

def _legacy_plugin_directories():
    candidates = {PLUGIN_DIR}
    plugin_root = default_orca_config_dir() / "orca_plugins"
    if plugin_root.is_dir():
        try:
            for settings_path in plugin_root.rglob("spoolman_settings.json"):
                candidates.add(settings_path.parent)
            for index_path in plugin_root.rglob("spoolman_import_index.json"):
                candidates.add(index_path.parent)
        except Exception:
            pass
    result = []
    for candidate in candidates:
        try:
            if candidate.resolve() != PERSISTENT_DIR.resolve() and candidate.is_dir():
                result.append(candidate)
        except Exception:
            continue
    return result

def migrate_legacy_plugin_storage():
    try:
        PERSISTENT_DIR.mkdir(parents=True, exist_ok=True)
    except Exception as exc:
        return {"success": False, "migrated": 0, "message": str(exc)}
    migrated = 0
    errors = []
    legacy_dirs = _legacy_plugin_directories()
    for file_name in PERSISTENT_FILE_NAMES:
        destination = PERSISTENT_DIR / file_name
        if destination.exists():
            continue
        sources = []
        for legacy_dir in legacy_dirs:
            source = legacy_dir / file_name
            try:
                if source.is_file():
                    sources.append(source)
            except Exception:
                pass
        sources.sort(key=lambda path: path.stat().st_mtime, reverse=True)
        for source in sources:
            try:
                if source.suffix.lower() == ".json":
                    parsed = json.loads(source.read_text(encoding="utf-8"))
                    if not isinstance(parsed, dict):
                        continue
                _atomic_copy_file(source, destination)
                migrated += 1
                _migration_log("Migrated " + str(source) + " to " + str(destination))
                break
            except Exception as exc:
                errors.append(str(source) + ": " + str(exc))
    for directory_name in PERSISTENT_DIRECTORY_NAMES:
        destination_dir = PERSISTENT_DIR / directory_name
        for legacy_dir in legacy_dirs:
            source_dir = legacy_dir / directory_name
            try:
                if not source_dir.is_dir():
                    continue
                destination_dir.mkdir(parents=True, exist_ok=True)
                for source in source_dir.rglob("*"):
                    if not source.is_file():
                        continue
                    relative = source.relative_to(source_dir)
                    destination = destination_dir / relative
                    if destination.exists():
                        continue
                    _atomic_copy_file(source, destination)
                    migrated += 1
                    _migration_log("Migrated " + str(source) + " to " + str(destination))
            except Exception as exc:
                errors.append(str(source_dir) + ": " + str(exc))
    if errors:
        _migration_log("Migration warnings: " + " | ".join(errors))
    return {
        "success": not errors,
        "migrated": migrated,
        "message": "Persistent storage migration completed.",
        "errors": errors,
    }

STORAGE_MIGRATION_RESULT = migrate_legacy_plugin_storage()
FULL_BACKUP_RETENTION = 10

PLUGIN_ERROR_LOG_MAX_BYTES = (
    2
    *
    1024
    *
    1024
)

IMPORT_INDEX_SCHEMA_VERSION = 2

MANAGED_PRESET_MARKER = (
    "; SpoolMan Importer managed preset"
)

SPOOL_ID_MARKER_PREFIX = (
    "; SpoolMan Spool ID:"
)

SPOOLMAN_MANAGED_PRESET_FIELDS = {
    "default_filament_colour",
    "filament_cost",
    "filament_density",
    "filament_diameter",
    "filament_flow_ratio",
    "filament_max_volumetric_speed",
    "filament_end_gcode",
    "filament_start_gcode",
    "filament_vendor",
    "inherits",
    "nozzle_temperature",
    "nozzle_temperature_initial_layer",
    "textured_plate_temp",
    "textured_plate_temp_initial_layer",
    "cool_plate_temp",
    "cool_plate_temp_initial_layer",
    "eng_plate_temp",
    "eng_plate_temp_initial_layer",
    "hot_plate_temp",
    "hot_plate_temp_initial_layer"
}




def normalize_spoolman_url(
    value
):

    clean_value = str(
        value
        or ""
    ).strip()

    if not clean_value:

        return ""

    try:

        parsed_url = (
            urllib.parse.urlsplit(
                clean_value
            )
        )

    except Exception:

        return clean_value.rstrip(
            "/"
        )

    scheme = str(
        parsed_url.scheme
        or ""
    ).strip().lower()

    netloc = str(
        parsed_url.netloc
        or ""
    ).strip()

    normalized_path = str(
        parsed_url.path
        or ""
    ).strip()

    normalized_path = (
        "/"
        +
        normalized_path.strip(
            "/"
        )
        if normalized_path.strip(
            "/"
        )
        else ""
    )

    lower_path = (
        normalized_path.lower()
    )

    known_api_suffixes = (
        "/api/v1/spool",
        "/api/v1/spool/"
    )

    for api_suffix in known_api_suffixes:

        normalized_suffix = (
            api_suffix.rstrip(
                "/"
            )
        )

        if lower_path.endswith(
            normalized_suffix
        ):

            normalized_path = (
                normalized_path[
                    :-len(
                        normalized_suffix
                    )
                ]
            )

            normalized_path = (
                normalized_path.rstrip(
                    "/"
                )
            )

            break

    return urllib.parse.urlunsplit((
        scheme,
        netloc,
        normalized_path,
        "",
        ""
    ))


def validate_spoolman_url(
    value
):

    normalized_url = (
        normalize_spoolman_url(
            value
        )
    )

    result = {
        "valid":
            False,

        "normalized_url":
            normalized_url,

        "scheme":
            "",

        "hostname":
            "",

        "port":
            None,

        "message":
            (
                "The SpoolMan URL is invalid."
            )
    }

    if not normalized_url:

        result["message"] = (
            "Enter the SpoolMan server URL."
        )

        return result

    try:

        parsed_url = (
            urllib.parse.urlsplit(
                normalized_url
            )
        )

    except Exception:

        result["message"] = (
            "The SpoolMan URL could not "
            "be parsed."
        )

        return result

    scheme = str(
        parsed_url.scheme
        or ""
    ).strip().lower()

    result["scheme"] = (
        scheme
    )

    if scheme not in {
        "http",
        "https"
    }:

        result["message"] = (
            "The SpoolMan URL must begin "
            "with http:// or https://."
        )

        return result

    hostname = str(
        parsed_url.hostname
        or ""
    ).strip()

    result["hostname"] = (
        hostname
    )

    if not hostname:

        result["message"] = (
            "The SpoolMan URL does not "
            "contain a valid hostname."
        )

        return result

    if (
        parsed_url.username is not None
        or
        parsed_url.password is not None
    ):

        result["message"] = (
            "Do not include a username or "
            "password in the SpoolMan URL."
        )

        return result

    try:

        parsed_port = (
            parsed_url.port
        )

    except ValueError:

        result["message"] = (
            "The SpoolMan URL contains "
            "an invalid port number."
        )

        return result

    result["port"] = (
        parsed_port
    )

    if (
        parsed_port is not None
        and
        (
            parsed_port < 1
            or
            parsed_port > 65535
        )
    ):

        result["message"] = (
            "The SpoolMan port number must "
            "be between 1 and 65535."
        )

        return result

    result["valid"] = True

    result["message"] = (
        "The SpoolMan URL is valid."
    )

    return result



RECOMMENDED_FIELD_MAPPINGS = {
    "acquired_date": "spool.extra.date_acquired",
    "filament_density": "filament.density",
    "filament_diameter": "filament.diameter",
    "filament_flow_ratio": "filament.extra.flow_ratio",
    "filament_max_volumetric_speed": "filament.extra.max_volumetric_speed",
    "nozzle_temperature": "filament.settings_extruder_temp",
    "nozzle_temperature_initial_layer": "filament.settings_extruder_temp",
    "textured_plate_temp": "filament.settings_bed_temp",
    "textured_plate_temp_initial_layer": "filament.settings_bed_temp",
    "cool_plate_temp": "filament.settings_bed_temp",
    "cool_plate_temp_initial_layer": "filament.settings_bed_temp",
    "eng_plate_temp": "filament.settings_bed_temp",
    "eng_plate_temp_initial_layer": "filament.settings_bed_temp",
    "hot_plate_temp": "filament.settings_bed_temp",
    "hot_plate_temp_initial_layer": "filament.settings_bed_temp"
}
FIELD_MAPPING_RANGES = {
    "filament_density": (0.1, 10.0),
    "filament_diameter": (0.5, 5.0),
    "filament_flow_ratio": (0.1, 3.0),
    "filament_max_volumetric_speed": (0.1, 100.0),
    "nozzle_temperature": (0.0, 500.0),
    "nozzle_temperature_initial_layer": (0.0, 500.0),
    "textured_plate_temp": (0.0, 200.0),
    "textured_plate_temp_initial_layer": (0.0, 200.0),
    "cool_plate_temp": (0.0, 200.0),
    "cool_plate_temp_initial_layer": (0.0, 200.0),
    "eng_plate_temp": (0.0, 200.0),
    "eng_plate_temp_initial_layer": (0.0, 200.0),
    "hot_plate_temp": (0.0, 200.0),
    "hot_plate_temp_initial_layer": (0.0, 200.0)
}
FIELD_MAPPING_LABELS = {
    "acquired_date": "Acquired date",
    "filament_type": "Material type",
    "filament_density": "Density",
    "filament_diameter": "Diameter",
    "filament_flow_ratio": "Flow ratio",
    "filament_max_volumetric_speed": "Maximum volumetric speed",
    "nozzle_temperature": "Nozzle temperature",
    "nozzle_temperature_initial_layer": "Initial nozzle temperature",
    "textured_plate_temp": "Textured plate temperature",
    "textured_plate_temp_initial_layer": "Initial textured plate temperature",
    "cool_plate_temp": "Cool plate temperature",
    "cool_plate_temp_initial_layer": "Initial cool plate temperature",
    "eng_plate_temp": "Engineering plate temperature",
    "eng_plate_temp_initial_layer": "Initial engineering plate temperature",
    "hot_plate_temp": "Smooth/high-temperature plate temperature",
    "hot_plate_temp_initial_layer": "Initial smooth/high-temperature plate temperature"
}

DEFAULT_SETTINGS = {
    "spoolman_url": "",
    "orca_filament_dir": "",
    "naming_template": "{brand} {material} #{spool_id}",
    "gcode_template": "SET_ACTIVE_SPOOL ID={spool_id}",
    "duplicate_behavior": "skip",
    "inheritance_behavior": "best_match",
    "plugin_theme": "orca_dark",
    "show_spoolman_web_tab": True,
    "show_spoolman_importer_tab": True,
    "inventory_visible_columns": [
        "status", "id", "brand", "material", "color", "remaining"
    ],
    "low_filament_threshold": 200,
    "field_mappings": dict(RECOMMENDED_FIELD_MAPPINGS),
    "update_channel": "stable",
    "automatic_update_checks": True,
    "last_update_check_at": "",
    "last_update_check_status": "never",
    "last_update_check_version": ""
}


INVENTORY_COLUMN_KEYS = (
    "status", "id", "brand", "material", "color", "remaining"
)


def normalize_inventory_columns(value):
    if not isinstance(value, list):
        return list(INVENTORY_COLUMN_KEYS)
    result = []
    for item in value:
        key = str(item or "").strip().lower()
        if key in INVENTORY_COLUMN_KEYS and key not in result:
            result.append(key)
    return result or list(INVENTORY_COLUMN_KEYS)


def normalize_low_filament_threshold(value):
    try:
        result = float(value)
    except Exception:
        result = 200.0
    return max(0.0, min(result, 100000.0))


def normalize_update_channel(value):
    channel = str(value or "stable").strip().lower()
    return channel if channel in {"disabled", "stable", "development"} else "stable"


def load_settings():

    settings = DEFAULT_SETTINGS.copy()

    if SETTINGS_FILE.exists():

        try:

            saved_settings = json.loads(
                SETTINGS_FILE.read_text(
                    encoding="utf-8"
                )
            )

            if isinstance(
                saved_settings,
                dict
            ):
                settings.update(
                    saved_settings
                )
                settings["inventory_visible_columns"] = normalize_inventory_columns(
                    settings.get("inventory_visible_columns")
                )
                settings["low_filament_threshold"] = normalize_low_filament_threshold(
                    settings.get("low_filament_threshold")
                )
                settings["spoolman_url"] = (
                    normalize_spoolman_url(
                        settings.get(
                            "spoolman_url",
                            ""
                        )
                    )
                )

        except Exception:
            pass

    configured_mappings = settings.get("field_mappings", {})
    settings["field_mappings"] = {
        key: str(configured_mappings.get(key, default) or "").strip()
        for key, default in RECOMMENDED_FIELD_MAPPINGS.items()
    }
    settings["update_channel"] = normalize_update_channel(settings.get("update_channel"))
    settings["automatic_update_checks"] = settings.get("automatic_update_checks", True) is True

    # Recovery safeguard: at least one page tab must remain available.
    # Prefer restoring the Importer tab because it also contains Settings.
    if (
        not settings.get("show_spoolman_web_tab", True)
        and
        not settings.get("show_spoolman_importer_tab", True)
    ):
        settings["show_spoolman_importer_tab"] = True

    return settings


def save_settings(settings):

    settings = dict(settings)
    settings["inventory_visible_columns"] = normalize_inventory_columns(
        settings.get("inventory_visible_columns")
    )
    settings["low_filament_threshold"] = normalize_low_filament_threshold(
        settings.get("low_filament_threshold")
    )
    configured_mappings = settings.get("field_mappings", {})
    settings["field_mappings"] = {
        key: str(configured_mappings.get(key, default) or "").strip()
        for key, default in RECOMMENDED_FIELD_MAPPINGS.items()
    }
    settings["update_channel"] = normalize_update_channel(settings.get("update_channel"))
    settings["automatic_update_checks"] = settings.get("automatic_update_checks", True) is True

    if (
        not settings.get("show_spoolman_web_tab", True)
        and
        not settings.get("show_spoolman_importer_tab", True)
    ):
        settings["show_spoolman_importer_tab"] = True

    settings["spoolman_url"] = (
        normalize_spoolman_url(
            settings.get(
                "spoolman_url",
                ""
            )
        )
    )

    SETTINGS_FILE.parent.mkdir(parents=True, exist_ok=True)
    temporary_path = SETTINGS_FILE.with_name(
        SETTINGS_FILE.name + ".tmp"
    )
    temporary_path.write_text(
        json.dumps(
            settings,
            indent=2
        ),
        encoding="utf-8"
    )
    os.replace(temporary_path, SETTINGS_FILE)


LIVE_FILAMENT_DIR_RESULT = (
    resolved_orca_filament_directory()
)


def active_orca_filament_directory():

    active_path = (
        LIVE_FILAMENT_DIR_RESULT.get(
            "path"
        )
    )

    if active_path is None:

        return None

    return Path(
        active_path
    )


def require_orca_filament_directory():

    active_path = (
        active_orca_filament_directory()
    )

    if active_path is None:

        raise RuntimeError(
            LIVE_FILAMENT_DIR_RESULT.get(
                "message",
                (
                    "An Orca filament folder must "
                    "be selected in Settings."
                )
            )
        )

    return active_path


def orca_filament_directory_options():

    profile_records = (
        discover_orca_user_profiles()
    )

    active_path = (
        active_orca_filament_directory()
    )

    options = []

    seen_paths = set()

    for record in profile_records:

        if not isinstance(
            record,
            dict
        ):

            continue

        filament_dir = record.get(
            "filament_dir"
        )

        if filament_dir is None:

            continue

        path_text = str(
            filament_dir
        ).strip()

        if not path_text:

            continue

        normalized_path = (
            path_text
            .replace(
                "\\",
                "/"
            )
            .rstrip(
                "/"
            )
            .lower()
        )

        if normalized_path in seen_paths:

            continue

        seen_paths.add(
            normalized_path
        )

        is_active = False

        if active_path is not None:

            is_active = (
                paths_refer_to_same_location(
                    filament_dir,
                    active_path
                )
            )

        options.append({
            "profile_name":
                str(
                    record.get(
                        "profile_name",
                        ""
                    )
                    or ""
                ),

            "filament_dir":
                path_text,

            "json_file_count":
                int(
                    record.get(
                        "json_file_count",
                        0
                    )
                    or 0
                ),

            "active":
                bool(
                    is_active
                ),

            "scan_error":
                str(
                    record.get(
                        "error",
                        ""
                    )
                    or ""
                )
        })

    options.sort(
        key=lambda option: (
            not option.get(
                "active",
                False
            ),
            str(
                option.get(
                    "profile_name",
                    ""
                )
            ).lower(),
            str(
                option.get(
                    "filament_dir",
                    ""
                )
            ).lower()
        )
    )

    return options


def load_import_index():

    if not IMPORT_INDEX_FILE.exists():

        return {}

    try:

        index_data = json.loads(
            IMPORT_INDEX_FILE.read_text(
                encoding="utf-8"
            )
        )

        if isinstance(
            index_data,
            dict
        ):

            return index_data

    except Exception:

        pass

    return {}


def import_index_schema_version(
    index_data
):

    if not isinstance(
        index_data,
        dict
    ):

        return 0

    schema_version = index_data.get(
        "schema_version"
    )

    if isinstance(
        schema_version,
        int
    ):

        return schema_version

    return 1


def normalize_index_profile_entry(
    profile_entry
):

    if not isinstance(
        profile_entry,
        dict
    ):

        return None

    preset_file = str(
        profile_entry.get(
            "preset_file",
            ""
        )
    ).strip()

    preset_name = str(
        profile_entry.get(
            "preset_name",
            ""
        )
    ).strip()

    if not preset_file:

        return None

    normalized_entry = dict(
        profile_entry
    )

    normalized_entry["preset_file"] = (
        preset_file
    )

    normalized_entry["preset_name"] = (
        preset_name
    )

    normalized_entry["managed"] = bool(
        profile_entry.get(
            "managed",
            True
        )
    )

    normalized_entry["primary"] = bool(
        profile_entry.get(
            "primary",
            False
        )
    )

    profile_id = str(
        profile_entry.get(
            "profile_id",
            ""
        )
    ).strip()

    if not profile_id:

        profile_id = preset_file.lower()

    normalized_entry["profile_id"] = (
        profile_id
    )

    return normalized_entry


def import_index_profiles_for_spool(
    index_data,
    spool_id
):

    if not isinstance(
        index_data,
        dict
    ):

        return []

    expected_id = str(
        spool_id
    ).strip()

    if not expected_id:

        return []

    schema_version = (
        import_index_schema_version(
            index_data
        )
    )

    profiles = []

    if schema_version >= 2:

        spools_data = index_data.get(
            "spools",
            {}
        )

        if not isinstance(
            spools_data,
            dict
        ):

            return []

        spool_entry = spools_data.get(
            expected_id
        )

        if not isinstance(
            spool_entry,
            dict
        ):

            return []

        profile_entries = spool_entry.get(
            "profiles",
            []
        )

        if not isinstance(
            profile_entries,
            list
        ):

            return []

        for profile_entry in profile_entries:

            normalized_entry = (
                normalize_index_profile_entry(
                    profile_entry
                )
            )

            if normalized_entry is not None:

                profiles.append(
                    normalized_entry
                )

        return profiles

    legacy_entry = index_data.get(
        expected_id
    )

    if not isinstance(
        legacy_entry,
        dict
    ):

        return []

    normalized_entry = (
        normalize_index_profile_entry(
            legacy_entry
        )
    )

    if normalized_entry is not None:

        normalized_entry["primary"] = True

        profiles.append(
            normalized_entry
        )

    return profiles


def primary_index_profile_for_spool(
    index_data,
    spool_id
):

    profiles = import_index_profiles_for_spool(
        index_data,
        spool_id
    )

    if not profiles:

        return None

    primary_profiles = [
        profile
        for profile in profiles
        if profile.get(
            "primary"
        )
    ]

    if len(primary_profiles) == 1:

        return primary_profiles[0]

    if len(profiles) == 1:

        return profiles[0]

    return None


def primary_profile_summary_for_spool(
    index_data,
    spool_id
):

    profiles = (
        import_index_profiles_for_spool(
            index_data,
            spool_id
        )
    )

    primary_profiles = [
        profile
        for profile in profiles
        if profile.get(
            "primary",
            False
        )
    ]

    if not profiles:

        return {
            "status":
                "no_profiles",

            "profile_count":
                0,

            "primary_count":
                0,

            "primary_profile":
                None,

            "message":
                "No indexed profiles were found."
        }

    if len(primary_profiles) == 1:

        return {
            "status":
                "selected",

            "profile_count":
                len(
                    profiles
                ),

            "primary_count":
                1,

            "primary_profile":
                primary_profiles[0],

            "message":
                (
                    "One default update target is selected."
                )
        }

    if len(primary_profiles) > 1:

        return {
            "status":
                "multiple_primary",

            "profile_count":
                len(
                    profiles
                ),

            "primary_count":
                len(
                    primary_profiles
                ),

            "primary_profile":
                None,

            "message":
                (
                    "More than one profile is marked "
                    "as primary."
                )
        }

    if len(profiles) == 1:

        return {
            "status":
                "single_not_primary",

            "profile_count":
                1,

            "primary_count":
                0,

            "primary_profile":
                profiles[0],

            "message":
                (
                    "The spool has one profile, but "
                    "it is not marked as primary."
                )
        }

    return {
        "status":
            "not_selected",

        "profile_count":
            len(
                profiles
            ),

        "primary_count":
            0,

        "primary_profile":
            None,

        "message":
            (
                "Multiple profiles exist, but no "
                "primary profile is selected."
            )
    }


def find_index_profile_for_selection(
    index_data,
    spool_id,
    profile_identifier
):

    expected_identifier = str(
        profile_identifier
        or ""
    ).strip().lower()

    if not expected_identifier:

        return None

    profiles = (
        import_index_profiles_for_spool(
            index_data,
            spool_id
        )
    )

    for profile in profiles:

        profile_id = str(
            profile.get(
                "profile_id",
                ""
            )
        ).strip().lower()

        preset_file = str(
            profile.get(
                "preset_file",
                ""
            )
        ).strip().lower()

        if expected_identifier in {
            profile_id,
            preset_file
        }:

            return profile

    return None


def validate_missing_index_profile_removal(
    index_data,
    spool_id,
    profile_identifier
):

    expected_spool_id = str(
        spool_id
        or ""
    ).strip()

    expected_identifier = str(
        profile_identifier
        or ""
    ).strip()

    if not expected_spool_id:

        return {
            "valid":
                False,

            "status":
                "invalid_spool_id",

            "profile":
                None,

            "preset_path":
                None,

            "message":
                "The spool ID is empty."
        }

    if not expected_identifier:

        return {
            "valid":
                False,

            "status":
                "invalid_profile_identifier",

            "profile":
                None,

            "preset_path":
                None,

            "message":
                "The profile identifier is empty."
        }

    if not isinstance(
        index_data,
        dict
    ):

        return {
            "valid":
                False,

            "status":
                "invalid_index",

            "profile":
                None,

            "preset_path":
                None,

            "message":
                "The import index is invalid."
        }

    schema_version = (
        import_index_schema_version(
            index_data
        )
    )

    if schema_version < 2:

        return {
            "valid":
                False,

            "status":
                "schema_upgrade_required",

            "profile":
                None,

            "preset_path":
                None,

            "message":
                (
                    "Removing one missing profile "
                    "requires a schema-v2 import index."
                )
        }

    profile = (
        find_index_profile_for_selection(
            index_data,
            expected_spool_id,
            expected_identifier
        )
    )

    if profile is None:

        return {
            "valid":
                False,

            "status":
                "profile_not_found",

            "profile":
                None,

            "preset_path":
                None,

            "message":
                (
                    "The selected profile was not found "
                    "in the import index."
                )
        }

    preset_path = (
        indexed_preset_path(
            profile
        )
    )

    if preset_path is None:

        return {
            "valid":
                False,

            "status":
                "folder_not_configured",

            "profile":
                profile,

            "preset_path":
                None,

            "message":
                (
                    "The indexed preset path could not "
                    "be resolved. Select a valid Orca "
                    "filament folder first."
                )
        }

    if preset_path.exists():

        return {
            "valid":
                False,

            "status":
                "preset_still_exists",

            "profile":
                profile,

            "preset_path":
                preset_path,

            "message":
                (
                    "The indexed preset file currently "
                    "exists. The index entry was not removed."
                )
        }

    validation = (
        validate_index_profile_entry(
            expected_spool_id,
            profile,
            index_data=index_data
        )
    )

    validation_status = str(
        validation.get(
            "status",
            "invalid"
        )
    )

    if validation_status != "missing":

        return {
            "valid":
                False,

            "status":
                "profile_not_confirmed_missing",

            "profile":
                profile,

            "preset_path":
                preset_path,

            "validation_status":
                validation_status,

            "message":
                (
                    "The index entry is not confirmed "
                    "missing. Its current status is "
                    +
                    validation_status
                    +
                    "."
                )
        }

    return {
        "valid":
            True,

        "status":
            "confirmed_missing",

        "spool_id":
            expected_spool_id,

        "profile":
            profile,

        "profile_identifier":
            expected_identifier,

        "preset_path":
            preset_path,

        "message":
            (
                "The indexed preset file is confirmed "
                "missing and can be removed safely."
            )
    }


def validate_moved_index_profile_relink(
    index_data,
    spool_id,
    profile_identifier
):

    expected_spool_id = str(
        spool_id
        or ""
    ).strip()

    expected_identifier = str(
        profile_identifier
        or ""
    ).strip()

    if not expected_spool_id:

        return {
            "valid":
                False,

            "status":
                "invalid_spool_id",

            "profile":
                None,

            "replacement_path":
                None,

            "replacement_record":
                None,

            "message":
                "The spool ID is empty."
        }

    if not expected_identifier:

        return {
            "valid":
                False,

            "status":
                "invalid_profile_identifier",

            "profile":
                None,

            "replacement_path":
                None,

            "replacement_record":
                None,

            "message":
                "The profile identifier is empty."
        }

    if not isinstance(
        index_data,
        dict
    ):

        return {
            "valid":
                False,

            "status":
                "invalid_index",

            "profile":
                None,

            "replacement_path":
                None,

            "replacement_record":
                None,

            "message":
                "The import index is invalid."
        }

    if (
        import_index_schema_version(
            index_data
        )
        <
        2
    ):

        return {
            "valid":
                False,

            "status":
                "schema_upgrade_required",

            "profile":
                None,

            "replacement_path":
                None,

            "replacement_record":
                None,

            "message":
                (
                    "Relinking a moved preset requires "
                    "a schema-v2 import index."
                )
        }

    profile = (
        find_index_profile_for_selection(
            index_data,
            expected_spool_id,
            expected_identifier
        )
    )

    if profile is None:

        return {
            "valid":
                False,

            "status":
                "profile_not_found",

            "profile":
                None,

            "replacement_path":
                None,

            "replacement_record":
                None,

            "message":
                (
                    "The selected profile was not found "
                    "in the import index."
                )
        }

    old_preset_path = (
        indexed_preset_path(
            profile
        )
    )

    if old_preset_path is None:

        return {
            "valid":
                False,

            "status":
                "folder_not_configured",

            "profile":
                profile,

            "replacement_path":
                None,

            "replacement_record":
                None,

            "message":
                (
                    "The indexed preset path could not "
                    "be resolved. Select a valid Orca "
                    "filament folder first."
                )
        }

    if old_preset_path.exists():

        return {
            "valid":
                False,

            "status":
                "indexed_file_exists",

            "profile":
                profile,

            "old_preset_path":
                old_preset_path,

            "replacement_path":
                None,

            "replacement_record":
                None,

            "message":
                (
                    "The indexed preset file currently "
                    "exists, so relinking is not needed."
                )
        }

    validation = (
        validate_index_profile_entry(
            expected_spool_id,
            profile,
            index_data=index_data
        )
    )

    validation_status = str(
        validation.get(
            "status",
            "invalid"
        )
        or "invalid"
    )

    if validation_status != "moved_or_renamed":

        return {
            "valid":
                False,

            "status":
                "profile_not_relinkable",

            "profile":
                profile,

            "old_preset_path":
                old_preset_path,

            "replacement_path":
                None,

            "replacement_record":
                None,

            "validation_status":
                validation_status,

            "message":
                (
                    "The index profile cannot be "
                    "relinked safely. Its current "
                    "status is "
                    +
                    validation_status
                    +
                    "."
                )
        }

    matching_paths = (
        validation.get(
            "matching_paths",
            []
        )
    )

    if not isinstance(
        matching_paths,
        list
    ):

        matching_paths = []

    replacement_paths = [
        Path(
            matching_path
        )
        for matching_path in matching_paths
        if matching_path is not None
    ]

    if len(replacement_paths) != 1:

        return {
            "valid":
                False,

            "status":
                "replacement_not_unique",

            "profile":
                profile,

            "old_preset_path":
                old_preset_path,

            "replacement_path":
                None,

            "replacement_record":
                None,

            "message":
                (
                    "Exactly one replacement preset "
                    "could not be identified."
                )
        }

    replacement_path = (
        replacement_paths[0]
    )

    if not replacement_path.exists():

        return {
            "valid":
                False,

            "status":
                "replacement_missing",

            "profile":
                profile,

            "old_preset_path":
                old_preset_path,

            "replacement_path":
                replacement_path,

            "replacement_record":
                None,

            "message":
                (
                    "The proposed replacement preset "
                    "no longer exists."
                )
        }

    if not replacement_path.is_file():

        return {
            "valid":
                False,

            "status":
                "replacement_not_file",

            "profile":
                profile,

            "old_preset_path":
                old_preset_path,

            "replacement_path":
                replacement_path,

            "replacement_record":
                None,

            "message":
                (
                    "The proposed replacement path "
                    "is not a preset file."
                )
        }

    detected_spool_id = (
        preset_managed_spool_id(
            replacement_path
        )
    )

    if detected_spool_id != expected_spool_id:

        return {
            "valid":
                False,

            "status":
                "replacement_id_mismatch",

            "profile":
                profile,

            "old_preset_path":
                old_preset_path,

            "replacement_path":
                replacement_path,

            "replacement_record":
                None,

            "detected_spool_id":
                detected_spool_id,

            "message":
                (
                    "The proposed replacement preset "
                    "does not contain the expected "
                    "SpoolMan ID."
                )
        }

    replacement_record = (
        managed_preset_record(
            replacement_path
        )
    )

    if not replacement_record.get(
        "valid",
        False
    ):

        return {
            "valid":
                False,

            "status":
                "replacement_invalid",

            "profile":
                profile,

            "old_preset_path":
                old_preset_path,

            "replacement_path":
                replacement_path,

            "replacement_record":
                replacement_record,

            "message":
                (
                    "The proposed replacement preset "
                    "could not be read as valid JSON."
                )
        }

    if not replacement_record.get(
        "managed",
        False
    ):

        return {
            "valid":
                False,

            "status":
                "replacement_unmanaged",

            "profile":
                profile,

            "old_preset_path":
                old_preset_path,

            "replacement_path":
                replacement_path,

            "replacement_record":
                replacement_record,

            "message":
                (
                    "The proposed replacement preset "
                    "does not contain the plugin's "
                    "management markers."
                )
        }

    profiles = (
        import_index_profiles_for_spool(
            index_data,
            expected_spool_id
        )
    )

    replacement_file_key = (
        replacement_path.name.lower()
    )

    selected_profile_id = str(
        profile.get(
            "profile_id",
            ""
        )
        or ""
    ).strip().lower()

    selected_preset_file = str(
        profile.get(
            "preset_file",
            ""
        )
        or ""
    ).strip().lower()

    for other_profile in profiles:

        if not isinstance(
            other_profile,
            dict
        ):

            continue

        other_profile_id = str(
            other_profile.get(
                "profile_id",
                ""
            )
            or ""
        ).strip().lower()

        other_preset_file = str(
            other_profile.get(
                "preset_file",
                ""
            )
            or ""
        ).strip().lower()

        is_selected_profile = (
            (
                selected_profile_id
                and
                other_profile_id
                ==
                selected_profile_id
            )
            or
            (
                selected_preset_file
                and
                other_preset_file
                ==
                selected_preset_file
            )
        )

        if is_selected_profile:

            continue

        if other_preset_file == replacement_file_key:

            return {
                "valid":
                    False,

                "status":
                    "replacement_already_indexed",

                "profile":
                    profile,

                "old_preset_path":
                    old_preset_path,

                "replacement_path":
                    replacement_path,

                "replacement_record":
                    replacement_record,

                "message":
                    (
                        "The replacement preset is "
                        "already represented by another "
                        "profile in the import index."
                    )
            }

    return {
        "valid":
            True,

        "status":
            "relink_ready",

        "spool_id":
            expected_spool_id,

        "profile":
            profile,

        "old_preset_path":
            old_preset_path,

        "replacement_path":
            replacement_path,

        "replacement_record":
            replacement_record,

        "message":
            (
                "The moved or renamed preset can be "
                "relinked safely."
            )
    }


def index_profiles_refer_to_same_entry(
    first_profile,
    second_profile
):

    if not isinstance(
        first_profile,
        dict
    ):

        return False

    if not isinstance(
        second_profile,
        dict
    ):

        return False

    first_profile_id = str(
        first_profile.get(
            "profile_id",
            ""
        )
        or ""
    ).strip().lower()

    second_profile_id = str(
        second_profile.get(
            "profile_id",
            ""
        )
        or ""
    ).strip().lower()

    if (
        first_profile_id
        and
        second_profile_id
    ):

        return (
            first_profile_id
            ==
            second_profile_id
        )

    first_preset_file = str(
        first_profile.get(
            "preset_file",
            ""
        )
        or ""
    ).strip().lower()

    second_preset_file = str(
        second_profile.get(
            "preset_file",
            ""
        )
        or ""
    ).strip().lower()

    if (
        first_preset_file
        and
        second_preset_file
    ):

        return (
            first_preset_file
            ==
            second_preset_file
        )

    return False


def relink_moved_index_profile(
    spool_id,
    profile_identifier
):

    migration = upgrade_import_index_to_schema_v2(
        save=True,
        create_backup=True
    )
    if not migration.get("success", False):
        return {
            "success": False,
            "status": "schema_upgrade_failed",
            "message": migration.get(
                "message",
                "The import index could not be upgraded to schema v2."
            ),
            "backup_path": migration.get("backup_path")
        }
    index_data = migration.get("index_data", {})

    validation = (
        validate_moved_index_profile_relink(
            index_data,
            spool_id,
            profile_identifier
        )
    )

    if not validation.get(
        "valid",
        False
    ):

        return {
            "success":
                False,

            "status":
                validation.get(
                    "status",
                    "validation_failed"
                ),

            "message":
                validation.get(
                    "message",
                    (
                        "The moved preset could not "
                        "be relinked."
                    )
                ),

            "backup_path":
                None
        }

    expected_spool_id = str(
        validation.get(
            "spool_id",
            ""
        )
        or ""
    ).strip()

    selected_profile = (
        validation.get(
            "profile"
        )
    )

    replacement_path = (
        validation.get(
            "replacement_path"
        )
    )

    replacement_record = (
        validation.get(
            "replacement_record"
        )
    )

    old_preset_path = (
        validation.get(
            "old_preset_path"
        )
    )

    if not isinstance(
        selected_profile,
        dict
    ):

        return {
            "success":
                False,

            "status":
                "invalid_selected_profile",

            "message":
                (
                    "The selected index profile "
                    "is invalid."
                ),

            "backup_path":
                None
        }

    if replacement_path is None:

        return {
            "success":
                False,

            "status":
                "replacement_path_missing",

            "message":
                (
                    "The replacement preset path "
                    "is unavailable."
                ),

            "backup_path":
                None
        }

    replacement_path = Path(
        replacement_path
    )

    if not isinstance(
        replacement_record,
        dict
    ):

        return {
            "success":
                False,

            "status":
                "replacement_record_invalid",

            "message":
                (
                    "The replacement preset record "
                    "is invalid."
                ),

            "backup_path":
                None
        }

    spools_data = index_data.get(
        "spools",
        {}
    )

    if not isinstance(
        spools_data,
        dict
    ):

        return {
            "success":
                False,

            "status":
                "invalid_spools_section",

            "message":
                (
                    "The schema-v2 spools section "
                    "is invalid."
                ),

            "backup_path":
                None
        }

    spool_entry = spools_data.get(
        expected_spool_id
    )

    if not isinstance(
        spool_entry,
        dict
    ):

        return {
            "success":
                False,

            "status":
                "spool_entry_not_found",

            "message":
                (
                    "The spool entry was not found "
                    "in the import index."
                ),

            "backup_path":
                None
        }

    profiles = spool_entry.get(
        "profiles",
        []
    )

    if not isinstance(
        profiles,
        list
    ):

        return {
            "success":
                False,

            "status":
                "invalid_profiles_section",

            "message":
                (
                    "The spool profiles section "
                    "is invalid."
                ),

            "backup_path":
                None
        }

    selected_positions = []

    for position, profile in enumerate(
        profiles
    ):

        if index_profiles_refer_to_same_entry(
            profile,
            selected_profile
        ):

            selected_positions.append(
                position
            )

    if len(selected_positions) != 1:

        return {
            "success":
                False,

            "status":
                "unexpected_match_count",

            "message":
                (
                    "Exactly one matching index "
                    "profile could not be identified."
                ),

            "backup_path":
                None
        }

    selected_position = (
        selected_positions[0]
    )

    stored_profile = profiles[
        selected_position
    ]

    if not isinstance(
        stored_profile,
        dict
    ):

        return {
            "success":
                False,

            "status":
                "stored_profile_invalid",

            "message":
                (
                    "The stored index profile "
                    "is invalid."
                ),

            "backup_path":
                None
        }

    backup_result = (
        backup_import_index()
    )

    if not backup_result.get(
        "success",
        False
    ):

        return {
            "success":
                False,

            "status":
                "backup_failed",

            "message":
                backup_result.get(
                    "message",
                    (
                        "The import index could not "
                        "be backed up."
                    )
                ),

            "backup_path":
                None
        }

    backup_path = (
        backup_result.get(
            "backup_path"
        )
    )

    old_preset_file = str(
        stored_profile.get(
            "preset_file",
            ""
        )
        or ""
    )

    old_preset_name = str(
        stored_profile.get(
            "preset_name",
            ""
        )
        or ""
    )

    replacement_name = str(
        replacement_record.get(
            "preset_name",
            ""
        )
        or ""
    ).strip()

    if not replacement_name:

        replacement_name = (
            replacement_path.stem
        )

    updated_profile = dict(
        stored_profile
    )

    updated_profile["preset_file"] = (
        replacement_path.name
    )

    updated_profile["preset_name"] = (
        replacement_name
    )

    updated_profile["profile_id"] = (
        replacement_path.name.lower()
    )

    updated_profile["managed"] = True

    updated_profile["relinked_at"] = (
        datetime.now().isoformat(
            timespec="seconds"
        )
    )

    updated_profile[
        "relinked_from_file"
    ] = old_preset_file

    profiles[
        selected_position
    ] = updated_profile

    spool_entry["profiles"] = profiles

    index_data["updated_at"] = (
        datetime.now().isoformat(
            timespec="seconds"
        )
    )

    try:

        save_import_index(
            index_data
        )

    except Exception as exc:

        restore_result = (
            restore_import_index_backup(
                backup_path
            )
        )

        restore_text = (
            "successful"
            if restore_result.get(
                "success",
                False
            )
            else "failed"
        )

        return {
            "success":
                False,

            "status":
                "write_failed",

            "message":
                (
                    "The moved preset could not "
                    "be relinked.\n\n"
                    +
                    str(
                        exc
                    )
                    +
                    "\n\nAutomatic index restore: "
                    +
                    restore_text
                ),

            "backup_path":
                backup_path
        }

    written_index = (
        load_import_index()
    )

    written_profile = (
        find_index_profile_for_selection(
            written_index,
            expected_spool_id,
            replacement_path.name
        )
    )

    if written_profile is None:

        restore_result = (
            restore_import_index_backup(
                backup_path
            )
        )

        restore_text = (
            "successful"
            if restore_result.get(
                "success",
                False
            )
            else "failed"
        )

        return {
            "success":
                False,

            "status":
                "post_write_profile_not_found",

            "message":
                (
                    "The relinked profile was not "
                    "found after saving the index.\n\n"
                    "Automatic index restore: "
                    +
                    restore_text
                ),

            "backup_path":
                backup_path
        }

    written_validation = (
        validate_index_profile_entry(
            expected_spool_id,
            written_profile,
            index_data=written_index
        )
    )

    if written_validation.get(
        "status"
    ) != "current":

        restore_result = (
            restore_import_index_backup(
                backup_path
            )
        )

        restore_text = (
            "successful"
            if restore_result.get(
                "success",
                False
            )
            else "failed"
        )

        return {
            "success":
                False,

            "status":
                "post_write_validation_failed",

            "message":
                (
                    "The relinked profile did not "
                    "validate as current after saving "
                    "the index.\n\n"
                    "Automatic index restore: "
                    +
                    restore_text
                ),

            "backup_path":
                backup_path
        }

    preserved_primary = bool(
        written_profile.get(
            "primary",
            False
        )
    )

    return {
        "success":
            True,

        "status":
            "profile_relinked",

        "spool_id":
            expected_spool_id,

        "old_preset_file":
            old_preset_file,

        "old_preset_name":
            old_preset_name,

        "new_preset_file":
            replacement_path.name,

        "new_preset_name":
            replacement_name,

        "old_preset_path":
            old_preset_path,

        "new_preset_path":
            replacement_path,

        "primary_preserved":
            preserved_primary,

        "backup_path":
            backup_path,

        "message":
            (
                "The moved or renamed preset was "
                "relinked in the import index."
            )
    }


def normalize_profiles_after_missing_cleanup(
    profiles,
    removed_primary
):

    if not isinstance(
        profiles,
        list
    ):

        return []

    remaining_profiles = [
        profile
        for profile in profiles
        if isinstance(
            profile,
            dict
        )
    ]

    if not remaining_profiles:

        return []

    if len(remaining_profiles) == 1:

        remaining_profiles[0][
            "primary"
        ] = True

        return remaining_profiles

    if removed_primary:

        for profile in remaining_profiles:

            profile["primary"] = False

        return remaining_profiles

    primary_profiles = [
        profile
        for profile in remaining_profiles
        if profile.get(
            "primary",
            False
        )
    ]

    if len(primary_profiles) > 1:

        for profile in remaining_profiles:

            profile["primary"] = False

    return remaining_profiles


def build_missing_index_cleanup_preview():

    index_data = (
        load_import_index()
    )

    schema_version = (
        import_index_schema_version(
            index_data
        )
    )

    result = {
        "valid":
            False,

        "status":
            "invalid_index",

        "schema_version":
            schema_version,

        "spool_count":
            0,

        "profile_count":
            0,

        "entries":
            [],

        "excluded_status_counts":
            {},

        "message":
            (
                "The import index could not be "
                "scanned for missing entries."
            )
    }

    if schema_version < 2:

        result["status"] = (
            "schema_upgrade_required"
        )

        result["message"] = (
            "Bulk missing-entry cleanup requires "
            "a schema-v2 import index."
        )

        return result

    spools_data = index_data.get(
        "spools",
        {}
    )

    if not isinstance(
        spools_data,
        dict
    ):

        result["status"] = (
            "invalid_spools_section"
        )

        result["message"] = (
            "The schema-v2 spools section "
            "is invalid."
        )

        return result

    entries = []

    excluded_status_counts = {}

    affected_spool_ids = set()

    for spool_id in sorted(
        spools_data.keys(),
        key=lambda value: (
            int(
                value
            )
            if str(
                value
            ).isdigit()
            else str(
                value
            )
        )
    ):

        profiles = (
            import_index_profiles_for_spool(
                index_data,
                spool_id
            )
        )

        for profile in profiles:

            validation = (
                validate_index_profile_entry(
                    spool_id,
                    profile,
                    index_data=index_data
                )
            )

            validation_status = str(
                validation.get(
                    "status",
                    "invalid"
                )
                or "invalid"
            )

            if validation_status != "missing":

                excluded_status_counts[
                    validation_status
                ] = (
                    excluded_status_counts.get(
                        validation_status,
                        0
                    )
                    +
                    1
                )

                continue

            preset_path = (
                validation.get(
                    "preset_path"
                )
            )

            profile_identifier = str(
                profile.get(
                    "profile_id",
                    ""
                )
                or
                profile.get(
                    "preset_file",
                    ""
                )
                or ""
            ).strip()

            if not profile_identifier:

                excluded_status_counts[
                    "invalid_identifier"
                ] = (
                    excluded_status_counts.get(
                        "invalid_identifier",
                        0
                    )
                    +
                    1
                )

                continue

            entries.append({
                "spool_id":
                    str(
                        spool_id
                    ),

                "profile_identifier":
                    profile_identifier,

                "profile_id":
                    str(
                        profile.get(
                            "profile_id",
                            ""
                        )
                        or ""
                    ),

                "preset_name":
                    str(
                        profile.get(
                            "preset_name",
                            ""
                        )
                        or ""
                    ),

                "preset_file":
                    str(
                        profile.get(
                            "preset_file",
                            ""
                        )
                        or ""
                    ),

                "preset_path":
                    (
                        str(
                            preset_path
                        )
                        if preset_path is not None
                        else ""
                    ),

                "primary":
                    bool(
                        profile.get(
                            "primary",
                            False
                        )
                    ),

                "validation_status":
                    validation_status,

                "validation_message":
                    str(
                        validation.get(
                            "message",
                            ""
                        )
                        or ""
                    )
            })

            affected_spool_ids.add(
                str(
                    spool_id
                )
            )

    result["valid"] = True

    result["status"] = (
        "preview_ready"
    )

    result["spool_count"] = len(
        affected_spool_ids
    )

    result["profile_count"] = len(
        entries
    )

    result["entries"] = entries

    result[
        "excluded_status_counts"
    ] = excluded_status_counts

    if entries:

        result["message"] = (
            "Confirmed-missing index entries "
            "are available for cleanup."
        )

    else:

        result["message"] = (
            "No confirmed-missing index entries "
            "were found."
        )

    return result


def format_missing_index_cleanup_preview(
    preview
):

    lines = []

    lines.append(
        "Bulk Missing Index Entry Cleanup Preview"
    )

    lines.append(
        ""
    )

    lines.append(
        "Index schema version: "
        +
        str(
            preview.get(
                "schema_version",
                0
            )
        )
    )

    lines.append(
        "Affected spool IDs: "
        +
        str(
            preview.get(
                "spool_count",
                0
            )
        )
    )

    lines.append(
        "Confirmed-missing profiles: "
        +
        str(
            preview.get(
                "profile_count",
                0
            )
        )
    )

    entries = preview.get(
        "entries",
        []
    )

    if not isinstance(
        entries,
        list
    ):

        entries = []

    current_spool_id = None

    for entry in entries:

        spool_id = str(
            entry.get(
                "spool_id",
                ""
            )
        )

        if spool_id != current_spool_id:

            lines.append(
                ""
            )

            lines.append(
                "Spool "
                +
                spool_id
                +
                ":"
            )

            current_spool_id = (
                spool_id
            )

        preset_file = str(
            entry.get(
                "preset_file",
                ""
            )
            or "Unknown preset"
        )

        primary_text = (
            " [Primary]"
            if entry.get(
                "primary",
                False
            )
            else ""
        )

        lines.append(
            "  - "
            +
            preset_file
            +
            primary_text
        )

    excluded_status_counts = (
        preview.get(
            "excluded_status_counts",
            {}
        )
    )

    if not isinstance(
        excluded_status_counts,
        dict
    ):

        excluded_status_counts = {}

    if excluded_status_counts:

        lines.append(
            ""
        )

        lines.append(
            "Entries excluded from cleanup:"
        )

        for status in sorted(
            excluded_status_counts.keys()
        ):

            lines.append(
                "  "
                +
                str(
                    status
                )
                +
                ": "
                +
                str(
                    excluded_status_counts.get(
                        status,
                        0
                    )
                )
            )

    lines.append(
        ""
    )

    lines.append(
        "This is a read-only preview."
    )

    lines.append(
        (
            "Only entries currently confirmed as "
            "missing would be eligible for cleanup."
        )
    )

    lines.append(
        (
            "Moved, renamed, ambiguous, current, "
            "unmanaged, and mismatched profiles "
            "are excluded."
        )
    )

    lines.append(
        (
            "No import-index or Orca preset file "
            "was changed."
        )
    )

    return "\n".join(
        lines
    )



def remove_all_confirmed_missing_index_profiles():

    index_data = (
        load_import_index()
    )

    schema_version = (
        import_index_schema_version(
            index_data
        )
    )

    if schema_version < 2:

        return {
            "success":
                False,

            "status":
                "schema_upgrade_required",

            "message":
                (
                    "Bulk missing-entry cleanup "
                    "requires a schema-v2 import index."
                ),

            "backup_path":
                None,

            "removed_profile_count":
                0,

            "removed_spool_count":
                0,

            "affected_spool_count":
                0,

            "removed_entries":
                []
        }

    preview = (
        build_missing_index_cleanup_preview()
    )

    if not preview.get(
        "valid",
        False
    ):

        return {
            "success":
                False,

            "status":
                preview.get(
                    "status",
                    "preview_failed"
                ),

            "message":
                preview.get(
                    "message",
                    (
                        "The import index could not "
                        "be scanned for missing entries."
                    )
                ),

            "backup_path":
                None,

            "removed_profile_count":
                0,

            "removed_spool_count":
                0,

            "affected_spool_count":
                0,

            "removed_entries":
                []
        }

    preview_entries = preview.get(
        "entries",
        []
    )

    if not isinstance(
        preview_entries,
        list
    ):

        preview_entries = []

    if not preview_entries:

        return {
            "success":
                False,

            "status":
                "nothing_to_remove",

            "message":
                (
                    "No confirmed-missing index "
                    "entries were found."
                ),

            "backup_path":
                None,

            "removed_profile_count":
                0,

            "removed_spool_count":
                0,

            "affected_spool_count":
                0,

            "removed_entries":
                []
        }

    spools_data = index_data.get(
        "spools",
        {}
    )

    if not isinstance(
        spools_data,
        dict
    ):

        return {
            "success":
                False,

            "status":
                "invalid_spools_section",

            "message":
                (
                    "The schema-v2 spools section "
                    "is invalid."
                ),

            "backup_path":
                None,

            "removed_profile_count":
                0,

            "removed_spool_count":
                0,

            "affected_spool_count":
                0,

            "removed_entries":
                []
        }

    candidate_identifiers = {}

    for entry in preview_entries:

        if not isinstance(
            entry,
            dict
        ):

            continue

        spool_id = str(
            entry.get(
                "spool_id",
                ""
            )
            or ""
        ).strip()

        profile_identifier = str(
            entry.get(
                "profile_identifier",
                ""
            )
            or ""
        ).strip().lower()

        if (
            not spool_id
            or
            not profile_identifier
        ):

            continue

        candidate_identifiers.setdefault(
            spool_id,
            set()
        ).add(
            profile_identifier
        )

    if not candidate_identifiers:

        return {
            "success":
                False,

            "status":
                "no_valid_candidates",

            "message":
                (
                    "No valid confirmed-missing "
                    "profile identifiers were found."
                ),

            "backup_path":
                None,

            "removed_profile_count":
                0,

            "removed_spool_count":
                0,

            "affected_spool_count":
                0,

            "removed_entries":
                []
        }

    removed_entries = []

    updated_spool_ids = set()

    removed_spool_ids = set()

    for spool_id in sorted(
        candidate_identifiers.keys(),
        key=lambda value: (
            int(
                value
            )
            if str(
                value
            ).isdigit()
            else str(
                value
            )
        )
    ):

        spool_entry = spools_data.get(
            spool_id
        )

        if not isinstance(
            spool_entry,
            dict
        ):

            continue

        profiles = spool_entry.get(
            "profiles",
            []
        )

        if not isinstance(
            profiles,
            list
        ):

            continue

        remaining_profiles = []

        removed_profiles = []

        removed_primary = False

        target_identifiers = (
            candidate_identifiers.get(
                spool_id,
                set()
            )
        )

        for profile in profiles:

            if not isinstance(
                profile,
                dict
            ):

                remaining_profiles.append(
                    profile
                )

                continue

            profile_id = str(
                profile.get(
                    "profile_id",
                    ""
                )
                or ""
            ).strip().lower()

            preset_file = str(
                profile.get(
                    "preset_file",
                    ""
                )
                or ""
            ).strip().lower()

            matches_candidate = (
                (
                    profile_id
                    and
                    profile_id
                    in target_identifiers
                )
                or
                (
                    preset_file
                    and
                    preset_file
                    in target_identifiers
                )
            )

            if not matches_candidate:

                remaining_profiles.append(
                    profile
                )

                continue

            validation = (
                validate_index_profile_entry(
                    spool_id,
                    profile,
                    index_data=index_data
                )
            )

            if validation.get(
                "status"
            ) != "missing":

                remaining_profiles.append(
                    profile
                )

                continue

            removed_profiles.append(
                profile
            )

            if profile.get(
                "primary",
                False
            ):

                removed_primary = True

        if not removed_profiles:

            continue

        for profile in removed_profiles:

            removed_entries.append({
                "spool_id":
                    spool_id,

                "profile_id":
                    str(
                        profile.get(
                            "profile_id",
                            ""
                        )
                        or ""
                    ),

                "preset_name":
                    str(
                        profile.get(
                            "preset_name",
                            ""
                        )
                        or ""
                    ),

                "preset_file":
                    str(
                        profile.get(
                            "preset_file",
                            ""
                        )
                        or ""
                    ),

                "was_primary":
                    bool(
                        profile.get(
                            "primary",
                            False
                        )
                    )
            })

        remaining_profiles = (
            normalize_profiles_after_missing_cleanup(
                remaining_profiles,
                removed_primary
            )
        )

        updated_spool_ids.add(
            spool_id
        )

        if not remaining_profiles:

            del spools_data[
                spool_id
            ]

            removed_spool_ids.add(
                spool_id
            )

        else:

            spool_entry["profiles"] = (
                remaining_profiles
            )

    if not removed_entries:

        return {
            "success":
                False,

            "status":
                "candidates_changed",

            "message":
                (
                    "The previewed entries are no "
                    "longer confirmed missing. Refresh "
                    "the preview and try again."
                ),

            "backup_path":
                None,

            "removed_profile_count":
                0,

            "removed_spool_count":
                0,

            "affected_spool_count":
                0,

            "removed_entries":
                []
        }

    backup_result = (
        backup_import_index()
    )

    if not backup_result.get(
        "success",
        False
    ):

        return {
            "success":
                False,

            "status":
                "backup_failed",

            "message":
                backup_result.get(
                    "message",
                    (
                        "The import index could not "
                        "be backed up."
                    )
                ),

            "backup_path":
                None,

            "removed_profile_count":
                0,

            "removed_spool_count":
                0,

            "affected_spool_count":
                0,

            "removed_entries":
                []
        }

    backup_path = (
        backup_result.get(
            "backup_path"
        )
    )

    index_data["updated_at"] = (
        datetime.now().isoformat(
            timespec="seconds"
        )
    )

    try:

        save_import_index(
            index_data
        )

    except Exception as exc:

        restore_result = (
            restore_import_index_backup(
                backup_path
            )
        )

        restore_text = (
            "successful"
            if restore_result.get(
                "success",
                False
            )
            else "failed"
        )

        return {
            "success":
                False,

            "status":
                "write_failed",

            "message":
                (
                    "The bulk missing-entry cleanup "
                    "could not be saved.\n\n"
                    +
                    str(
                        exc
                    )
                    +
                    "\n\nAutomatic index restore: "
                    +
                    restore_text
                ),

            "backup_path":
                backup_path,

            "removed_profile_count":
                0,

            "removed_spool_count":
                0,

            "affected_spool_count":
                0,

            "removed_entries":
                []
        }

    written_index = (
        load_import_index()
    )

    remaining_removed_entries = []

    for removed_entry in removed_entries:

        spool_id = str(
            removed_entry.get(
                "spool_id",
                ""
            )
        )

        profile_identifier = str(
            removed_entry.get(
                "profile_id",
                ""
            )
            or
            removed_entry.get(
                "preset_file",
                ""
            )
            or ""
        )

        remaining_match = (
            find_index_profile_for_selection(
                written_index,
                spool_id,
                profile_identifier
            )
        )

        if remaining_match is not None:

            remaining_removed_entries.append(
                removed_entry
            )

    if remaining_removed_entries:

        restore_result = (
            restore_import_index_backup(
                backup_path
            )
        )

        restore_text = (
            "successful"
            if restore_result.get(
                "success",
                False
            )
            else "failed"
        )

        return {
            "success":
                False,

            "status":
                "post_write_removal_failed",

            "message":
                (
                    "One or more confirmed-missing "
                    "profiles remained in the index "
                    "after cleanup.\n\n"
                    "Automatic index restore: "
                    +
                    restore_text
                ),

            "backup_path":
                backup_path,

            "removed_profile_count":
                0,

            "removed_spool_count":
                0,

            "affected_spool_count":
                0,

            "removed_entries":
                []
        }

    written_validation = (
        validate_proposed_import_index(
            written_index,
            allow_empty=True
        )
    )

    if not written_validation.get(
        "valid",
        False
    ):

        restore_result = (
            restore_import_index_backup(
                backup_path
            )
        )

        restore_text = (
            "successful"
            if restore_result.get(
                "success",
                False
            )
            else "failed"
        )

        return {
            "success":
                False,

            "status":
                "post_write_validation_failed",

            "message":
                (
                    "The cleaned import index failed "
                    "post-write validation.\n\n"
                    +
                    format_proposed_index_validation(
                        written_validation
                    )
                    +
                    "\n\nAutomatic index restore: "
                    +
                    restore_text
                ),

            "backup_path":
                backup_path,

            "removed_profile_count":
                0,

            "removed_spool_count":
                0,

            "affected_spool_count":
                0,

            "removed_entries":
                []
        }

    return {
        "success":
            True,

        "status":
            "missing_profiles_removed",

        "message":
            (
                "All still-confirmed-missing index "
                "entries were removed."
            ),

        "backup_path":
            backup_path,

        "removed_profile_count":
            len(
                removed_entries
            ),

        "removed_spool_count":
            len(
                removed_spool_ids
            ),

        "affected_spool_count":
            len(
                updated_spool_ids
            ),

        "removed_entries":
            removed_entries
    }


def remove_missing_index_profile(
    spool_id,
    profile_identifier
):

    index_data = (
        load_import_index()
    )

    validation = (
        validate_missing_index_profile_removal(
            index_data,
            spool_id,
            profile_identifier
        )
    )

    if not validation.get(
        "valid",
        False
    ):

        return {
            "success":
                False,

            "status":
                validation.get(
                    "status",
                    "validation_failed"
                ),

            "message":
                validation.get(
                    "message",
                    (
                        "The missing index entry "
                        "could not be removed."
                    )
                ),

            "backup_path":
                None
        }

    expected_spool_id = str(
        validation.get(
            "spool_id",
            ""
        )
    ).strip()

    selected_profile = (
        validation.get(
            "profile"
        )
    )

    if not isinstance(
        selected_profile,
        dict
    ):

        return {
            "success":
                False,

            "status":
                "invalid_selected_profile",

            "message":
                (
                    "The selected index profile "
                    "is invalid."
                ),

            "backup_path":
                None
        }

    spools_data = index_data.get(
        "spools",
        {}
    )

    if not isinstance(
        spools_data,
        dict
    ):

        return {
            "success":
                False,

            "status":
                "invalid_spools_section",

            "message":
                (
                    "The schema-v2 spools section "
                    "is invalid."
                ),

            "backup_path":
                None
        }

    spool_entry = spools_data.get(
        expected_spool_id
    )

    if not isinstance(
        spool_entry,
        dict
    ):

        return {
            "success":
                False,

            "status":
                "spool_entry_not_found",

            "message":
                (
                    "The spool entry was not found "
                    "in the import index."
                ),

            "backup_path":
                None
        }

    profiles = spool_entry.get(
        "profiles",
        []
    )

    if not isinstance(
        profiles,
        list
    ):

        return {
            "success":
                False,

            "status":
                "invalid_profiles_section",

            "message":
                (
                    "The spool profiles section "
                    "is invalid."
                ),

            "backup_path":
                None
        }

    remaining_profiles = []

    removed_profiles = []

    for profile in profiles:

        if index_profiles_refer_to_same_entry(
            profile,
            selected_profile
        ):

            removed_profiles.append(
                profile
            )

        else:

            remaining_profiles.append(
                profile
            )

    if len(removed_profiles) != 1:

        return {
            "success":
                False,

            "status":
                "unexpected_match_count",

            "message":
                (
                    "Exactly one matching index "
                    "profile could not be identified."
                ),

            "backup_path":
                None
        }

    backup_result = (
        backup_import_index()
    )

    if not backup_result.get(
        "success",
        False
    ):

        return {
            "success":
                False,

            "status":
                "backup_failed",

            "message":
                backup_result.get(
                    "message",
                    (
                        "The import index could not "
                        "be backed up."
                    )
                ),

            "backup_path":
                None
        }

    backup_path = backup_result.get(
        "backup_path"
    )

    removed_profile = (
        removed_profiles[0]
    )

    removed_was_primary = bool(
        removed_profile.get(
            "primary",
            False
        )
    )

    if not remaining_profiles:

        del spools_data[
            expected_spool_id
        ]

    else:

        if len(remaining_profiles) == 1:

            remaining_profiles[0][
                "primary"
            ] = True

        elif removed_was_primary:

            for profile in remaining_profiles:

                if isinstance(
                    profile,
                    dict
                ):

                    profile["primary"] = False

        spool_entry["profiles"] = (
            remaining_profiles
        )

    index_data["updated_at"] = (
        datetime.now().isoformat(
            timespec="seconds"
        )
    )

    try:

        save_import_index(
            index_data
        )

    except Exception as exc:

        restore_result = (
            restore_import_index_backup(
                backup_path
            )
        )

        restore_text = (
            "successful"
            if restore_result.get(
                "success",
                False
            )
            else "failed"
        )

        return {
            "success":
                False,

            "status":
                "write_failed",

            "message":
                (
                    "The missing index entry could "
                    "not be removed.\n\n"
                    +
                    str(
                        exc
                    )
                    +
                    "\n\nAutomatic index restore: "
                    +
                    restore_text
                ),

            "backup_path":
                backup_path
        }

    written_index = (
        load_import_index()
    )

    remaining_match = (
        find_index_profile_for_selection(
            written_index,
            expected_spool_id,
            profile_identifier
        )
    )

    if remaining_match is not None:

        restore_result = (
            restore_import_index_backup(
                backup_path
            )
        )

        restore_text = (
            "successful"
            if restore_result.get(
                "success",
                False
            )
            else "failed"
        )

        return {
            "success":
                False,

            "status":
                "post_write_validation_failed",

            "message":
                (
                    "The removed profile was still "
                    "present after saving the index.\n\n"
                    "Automatic index restore: "
                    +
                    restore_text
                ),

            "backup_path":
                backup_path
        }

    return {
        "success":
            True,

        "status":
            "missing_profile_removed",

        "spool_id":
            expected_spool_id,

        "preset_file":
            str(
                removed_profile.get(
                    "preset_file",
                    ""
                )
            ),

        "preset_name":
            str(
                removed_profile.get(
                    "preset_name",
                    ""
                )
            ),

        "removed_was_primary":
            removed_was_primary,

        "remaining_profile_count":
            len(
                remaining_profiles
            ),

        "spool_entry_removed":
            not remaining_profiles,

        "backup_path":
            backup_path,

        "message":
            (
                "The confirmed-missing profile "
                "was removed from the import index."
            )
    }


def validate_primary_profile_selection(
    index_data,
    spool_id,
    profile_identifier
):

    expected_id = str(
        spool_id
        or ""
    ).strip()

    if not expected_id:

        return {
            "valid":
                False,

            "profile":
                None,

            "message":
                "The spool ID is empty."
        }

    profiles = (
        import_index_profiles_for_spool(
            index_data,
            expected_id
        )
    )

    if not profiles:

        return {
            "valid":
                False,

            "profile":
                None,

            "message":
                (
                    "No indexed profiles exist "
                    "for this spool."
                )
        }

    selected_profile = (
        find_index_profile_for_selection(
            index_data,
            expected_id,
            profile_identifier
        )
    )

    if selected_profile is None:

        return {
            "valid":
                False,

            "profile":
                None,

            "message":
                (
                    "The selected profile was not "
                    "found in the import index."
                )
        }

    preset_path = indexed_preset_path(
        selected_profile
    )

    if (
        preset_path is None
        or not preset_path.exists()
    ):

        return {
            "valid":
                False,

            "profile":
                selected_profile,

            "message":
                (
                    "The selected profile file "
                    "could not be found."
                )
        }

    detected_id = (
        preset_managed_spool_id(
            preset_path
        )
    )

    if detected_id != expected_id:

        return {
            "valid":
                False,

            "profile":
                selected_profile,

            "message":
                (
                    "The selected profile does not "
                    "contain the expected SpoolMan ID."
                )
        }

    return {
        "valid":
            True,

        "profile":
            selected_profile,

        "preset_path":
            preset_path,

        "message":
            (
                "The selected profile is valid."
            )
    }


def set_primary_profile(
    spool_id,
    profile_identifier
):

    index_data = load_import_index()

    schema_version = (
        import_index_schema_version(
            index_data
        )
    )

    if schema_version < 2:

        return {
            "success":
                False,

            "message":
                (
                    "Primary profile selection "
                    "requires a schema-v2 index."
                )
        }

    validation = (
        validate_primary_profile_selection(
            index_data,
            spool_id,
            profile_identifier
        )
    )

    if not validation.get(
        "valid",
        False
    ):

        return {
            "success":
                False,

            "message":
                validation.get(
                    "message",
                    (
                        "The selected primary "
                        "profile is invalid."
                    )
                )
        }

    expected_id = str(
        spool_id
        or ""
    ).strip()

    spools_data = index_data.get(
        "spools",
        {}
    )

    if not isinstance(
        spools_data,
        dict
    ):

        return {
            "success":
                False,

            "message":
                (
                    "The schema-v2 spools section "
                    "is invalid."
                )
        }

    spool_entry = spools_data.get(
        expected_id
    )

    if not isinstance(
        spool_entry,
        dict
    ):

        return {
            "success":
                False,

            "message":
                (
                    "The spool index entry "
                    "could not be found."
                )
        }

    profiles = spool_entry.get(
        "profiles",
        []
    )

    if not isinstance(
        profiles,
        list
    ):

        return {
            "success":
                False,

            "message":
                (
                    "The spool profiles section "
                    "is invalid."
                )
        }

    selected_profile = validation.get(
        "profile",
        {}
    )

    if not isinstance(
        selected_profile,
        dict
    ):

        return {
            "success":
                False,

            "message":
                (
                    "The selected index profile "
                    "is invalid."
                )
        }

    selected_profile_id = str(
        selected_profile.get(
            "profile_id",
            ""
        )
        or ""
    ).strip().lower()

    selected_preset_file = str(
        selected_profile.get(
            "preset_file",
            ""
        )
        or ""
    ).strip().lower()

    selected_count = 0

    for profile in profiles:

        if not isinstance(
            profile,
            dict
        ):

            continue

        profile_id = str(
            profile.get(
                "profile_id",
                ""
            )
            or ""
        ).strip().lower()

        preset_file = str(
            profile.get(
                "preset_file",
                ""
            )
            or ""
        ).strip().lower()

        is_selected = False

        if (
            selected_profile_id
            and
            profile_id == selected_profile_id
        ):

            is_selected = True

        elif (
            selected_preset_file
            and
            preset_file == selected_preset_file
        ):

            is_selected = True

        profile["primary"] = (
            is_selected
        )

        if is_selected:

            selected_count += 1

    if selected_count != 1:

        return {
            "success":
                False,

            "message":
                (
                    "Exactly one matching profile "
                    "could not be selected."
                )
        }

    index_data["updated_at"] = (
        datetime.now().isoformat(
            timespec="seconds"
        )
    )

    try:

        save_import_index(
            index_data
        )

    except Exception as exc:

        return {
            "success":
                False,

            "message":
                (
                    "The primary profile could "
                    "not be saved.\n\n"
                    +
                    str(
                        exc
                    )
                )
        }

    return {
        "success":
            True,

        "spool_id":
            expected_id,

        "preset_file":
            selected_profile.get(
                "preset_file",
                ""
            ),

        "preset_name":
            selected_profile.get(
                "preset_name",
                ""
            ),

        "message":
            "The primary profile was updated."
    }


def primary_profile_selection_data():

    index_data = load_import_index()

    schema_version = import_index_schema_version(index_data)

    if schema_version >= 2:
        spools_data = index_data.get("spools", {})
        if not isinstance(spools_data, dict):
            return []
        spool_ids = list(spools_data.keys())
    else:
        # Schema-v1 indexes store spool IDs directly at the root. The
        # inventory health scanner already supports this format, so the
        # management panel must not silently return an empty data set.
        spool_ids = [
            key
            for key, value in index_data.items()
            if str(key).isdigit() and isinstance(value, dict)
        ]

    selection_data = []

    for spool_id in sorted(
        spool_ids,
        key=lambda value: (
            int(value)
            if str(value).isdigit()
            else str(value)
        )
    ):

        profiles = (
            import_index_profiles_for_spool(
                index_data,
                spool_id
            )
        )

        if not profiles:

            continue

        has_multiple_profiles = (
            len(
                profiles
            )
            >=
            2
        )

        has_actionable_profile = False

        for profile in profiles:

            validation = (
                validate_index_profile_entry(
                    spool_id,
                    profile,
                    index_data=index_data
                )
            )

            validation_status = str(
                validation.get(
                    "status",
                    "invalid"
                )
                or "invalid"
            )

            if validation_status in {
                "missing",
                "moved_or_renamed"
            }:

                has_actionable_profile = True

                break

        # Include every indexed spool group, including healthy groups with
        # one linked preset.
        profile_options = []

        for profile in profiles:

            validation = (
                validate_index_profile_entry(
                    spool_id,
                    profile,
                    index_data=index_data
                )
            )

            validation_status = str(
                validation.get(
                    "status",
                    "invalid"
                )
                or "invalid"
            )

            validation_message = str(
                validation.get(
                    "message",
                    ""
                )
                or ""
            )

            matching_paths = (
                validation.get(
                    "matching_paths",
                    []
                )
            )

            if not isinstance(
                matching_paths,
                list
            ):

                matching_paths = []

            replacement_paths = [
                Path(
                    matching_path
                )
                for matching_path in matching_paths
                if matching_path is not None
            ]

            replacement_path = None

            if (
                validation_status
                ==
                "moved_or_renamed"
                and
                len(
                    replacement_paths
                )
                ==
                1
            ):

                replacement_path = (
                    replacement_paths[0]
                )

            replacement_record = None

            if replacement_path is not None:

                replacement_record = (
                    managed_preset_record(
                        replacement_path
                    )
                )

            replacement_preset_name = ""

            if isinstance(
                replacement_record,
                dict
            ):

                replacement_preset_name = str(
                    replacement_record.get(
                        "preset_name",
                        ""
                    )
                    or ""
                ).strip()

            if (
                not replacement_preset_name
                and
                replacement_path is not None
            ):

                replacement_preset_name = (
                    replacement_path.stem
                )

            profile_options.append({
                "profile_id":
                    str(
                        profile.get(
                            "profile_id",
                            ""
                        )
                        or ""
                    ),

                "preset_name":
                    str(
                        profile.get(
                            "preset_name",
                            ""
                        )
                        or ""
                    ),

                "preset_file":
                    str(
                        profile.get(
                            "preset_file",
                            ""
                        )
                        or ""
                    ),

                "primary":
                    bool(
                        profile.get(
                            "primary",
                            False
                        )
                    ),

                "validation_status":
                    validation_status,

                "validation_message":
                    validation_message,

                "can_remove_missing":
                    (
                        validation_status
                        ==
                        "missing"
                    ),

                "can_relink_moved":
                    (
                        validation_status
                        ==
                        "moved_or_renamed"
                        and
                        replacement_path
                        is not None
                    ),

                "replacement_preset_file":
                    (
                        replacement_path.name
                        if replacement_path is not None
                        else ""
                    ),

                "replacement_preset_name":
                    replacement_preset_name,

                "replacement_preset_path":
                    (
                        str(
                            replacement_path
                        )
                        if replacement_path is not None
                        else ""
                    )
            })

        missing_profile_count = sum(
            1
            for profile_option
            in profile_options
            if profile_option.get(
                "validation_status"
            ) == "missing"
        )

        moved_profile_count = sum(
            1
            for profile_option
            in profile_options
            if profile_option.get(
                "validation_status"
            ) == "moved_or_renamed"
        )

        current_profile_count = sum(
            1
            for profile_option
            in profile_options
            if profile_option.get(
                "validation_status"
            ) == "current"
        )

        other_warning_profile_count = sum(
            1
            for profile_option
            in profile_options
            if profile_option.get(
                "validation_status"
            )
            not in {
                "current",
                "missing",
                "moved_or_renamed"
            }
        )

        summary = (
            primary_profile_summary_for_spool(
                index_data,
                spool_id
            )
        )

        selection_data.append({
            "spool_id":
                str(
                    spool_id
                ),

            "status":
                summary.get(
                    "status",
                    "not_selected"
                ),

            "message":
                summary.get(
                    "message",
                    ""
                ),

            "missing_profile_count":
                missing_profile_count,

            "has_missing_profiles":
                missing_profile_count > 0,

            "moved_profile_count":
                moved_profile_count,

            "has_moved_profiles":
                moved_profile_count > 0,

            "current_profile_count":
                current_profile_count,

            "profile_count":
                len(profile_options),

            "single_profile":
                len(profile_options) == 1,

            "other_warning_profile_count":
                other_warning_profile_count,

            "has_other_warnings":
                other_warning_profile_count > 0,

            "profiles":
                profile_options
        })

    selection_data.sort(
        key=lambda spool_entry: (
            (
                0
                if spool_entry.get(
                    "missing_profile_count",
                    0
                ) > 0
                else
                1
                if spool_entry.get(
                    "moved_profile_count",
                    0
                ) > 0
                else
                2
                if spool_entry.get(
                    "other_warning_profile_count",
                    0
                ) > 0
                else
                3
            ),
            (
                int(
                    spool_entry.get(
                        "spool_id",
                        0
                    )
                )
                if str(
                    spool_entry.get(
                        "spool_id",
                        ""
                    )
                ).isdigit()
                else str(
                    spool_entry.get(
                        "spool_id",
                        ""
                    )
                )
            )
        )
    )

    return selection_data


def managed_preset_record(
    preset_path
):

    try:

        preset_data = json.loads(
            preset_path.read_text(
                encoding="utf-8"
            )
        )

    except Exception as exc:

        return {
            "valid":
                False,

            "managed":
                False,

            "preset_path":
                preset_path,

            "preset_file":
                preset_path.name,

            "preset_name":
                "",

            "spool_id":
                None,

            "error":
                str(exc)
        }

    spool_id = preset_managed_spool_id(
        preset_path
    )

    preset_name = str(
        preset_data.get(
            "name",
            ""
        )
        or ""
    ).strip()

    filament_settings_id = preset_data.get(
        "filament_settings_id",
        []
    )

    if isinstance(
        filament_settings_id,
        list
    ):

        settings_ids = [
            str(value)
            for value in filament_settings_id
        ]

    elif filament_settings_id:

        settings_ids = [
            str(
                filament_settings_id
            )
        ]

    else:

        settings_ids = []

    return {
        "valid":
            True,

        "managed":
            spool_id is not None,

        "preset_path":
            preset_path,

        "preset_file":
            preset_path.name,

        "preset_name":
            preset_name,

        "filament_settings_id":
            settings_ids,

        "spool_id":
            spool_id,

        "error":
            ""
    }


def scan_managed_preset_records():

    records = []

    filament_dir = (
        active_orca_filament_directory()
    )

    if (
        filament_dir is None
        or not filament_dir.exists()
    ):

        return records

    try:

        preset_paths = sorted(
            filament_dir.glob(
                "*.json"
            ),
            key=lambda path: (
                path.name.lower()
            )
        )

    except Exception:

        return records

    for preset_path in preset_paths:

        record = managed_preset_record(
            preset_path
        )

        if record.get(
            "managed",
            False
        ):

            records.append(
                record
            )

    return records


def managed_presets_by_spool_id():

    grouped_records = {}

    for record in scan_managed_preset_records():

        spool_id = str(
            record.get(
                "spool_id",
                ""
            )
            or ""
        ).strip()

        if not spool_id:

            continue

        grouped_records.setdefault(
            spool_id,
            []
        ).append(
            record
        )

    return grouped_records


def duplicate_preset_names(
    records
):

    names = {}

    for record in records:

        preset_name = str(
            record.get(
                "preset_name",
                ""
            )
            or ""
        ).strip()

        if not preset_name:

            continue

        names.setdefault(
            preset_name,
            []
        ).append(
            record
        )

    return {
        preset_name:
            matching_records

        for (
            preset_name,
            matching_records
        ) in names.items()

        if len(
            matching_records
        ) > 1
    }


def build_import_index_scan_report():

    index_data = load_import_index()

    managed_records = (
        scan_managed_preset_records()
    )

    grouped_records = (
        managed_presets_by_spool_id()
    )

    duplicate_names = (
        duplicate_preset_names(
            managed_records
        )
    )

    indexed_spool_ids = set()

    if (
        import_index_schema_version(
            index_data
        )
        >= 2
    ):

        spools_data = index_data.get(
            "spools",
            {}
        )

        if isinstance(
            spools_data,
            dict
        ):

            indexed_spool_ids = {
                str(spool_id)
                for spool_id
                in spools_data.keys()
            }

    else:

        indexed_spool_ids = {
            str(spool_id)
            for spool_id
            in index_data.keys()
        }

    managed_spool_ids = set(
        grouped_records.keys()
    )

    unindexed_spool_ids = sorted(
        managed_spool_ids -
        indexed_spool_ids
    )

    indexed_without_managed_files = sorted(
        indexed_spool_ids -
        managed_spool_ids
    )

    multiple_profile_spool_ids = sorted(
        spool_id

        for (
            spool_id,
            records
        ) in grouped_records.items()

        if len(records) > 1
    )

    return {
        "schema_version":
            import_index_schema_version(
                index_data
            ),

        "managed_profile_count":
            len(
                managed_records
            ),

        "managed_spool_count":
            len(
                managed_spool_ids
            ),

        "indexed_spool_count":
            len(
                indexed_spool_ids
            ),

        "multiple_profile_spool_ids":
            multiple_profile_spool_ids,

        "unindexed_spool_ids":
            unindexed_spool_ids,

        "indexed_without_managed_files":
            indexed_without_managed_files,

        "duplicate_preset_names":
            duplicate_names,

        "managed_records":
            managed_records,

        "records_by_spool_id":
            grouped_records
    }


def proposed_index_profile_from_record(
    record,
    existing_profile=None
):

    if not isinstance(
        record,
        dict
    ):

        return None

    preset_file = str(
        record.get(
            "preset_file",
            ""
        )
        or ""
    ).strip()

    preset_name = str(
        record.get(
            "preset_name",
            ""
        )
        or ""
    ).strip()

    if not preset_file:

        return None

    profile_entry = {
        "profile_id":
            preset_file.lower(),

        "preset_name":
            preset_name,

        "preset_file":
            preset_file,

        "managed":
            True,

        "primary":
            False
    }

    if isinstance(
        existing_profile,
        dict
    ):

        imported_at = existing_profile.get(
            "imported_at"
        )

        if imported_at:

            profile_entry["imported_at"] = (
                str(
                    imported_at
                )
            )

        profile_entry["primary"] = bool(
            existing_profile.get(
                "primary",
                False
            )
        )

    return profile_entry


def matching_existing_index_profile(
    existing_profiles,
    preset_file
):

    expected_file = str(
        preset_file
    ).strip().lower()

    if not expected_file:

        return None

    for existing_profile in existing_profiles:

        if not isinstance(
            existing_profile,
            dict
        ):

            continue

        existing_file = str(
            existing_profile.get(
                "preset_file",
                ""
            )
        ).strip().lower()

        if existing_file == expected_file:

            return existing_profile

    return None


def proposed_profiles_for_spool(
    spool_id,
    records,
    existing_index
):

    existing_profiles = (
        import_index_profiles_for_spool(
            existing_index,
            spool_id
        )
    )

    proposed_profiles = []

    for record in records:

        preset_file = str(
            record.get(
                "preset_file",
                ""
            )
            or ""
        ).strip()

        existing_profile = (
            matching_existing_index_profile(
                existing_profiles,
                preset_file
            )
        )

        proposed_profile = (
            proposed_index_profile_from_record(
                record,
                existing_profile
            )
        )

        if proposed_profile is not None:

            proposed_profiles.append(
                proposed_profile
            )

    proposed_profiles.sort(
        key=lambda profile: (
            profile.get(
                "preset_file",
                ""
            ).lower()
        )
    )

    primary_profiles = [
        profile
        for profile in proposed_profiles
        if profile.get(
            "primary",
            False
        )
    ]

    if len(proposed_profiles) == 1:

        proposed_profiles[0][
            "primary"
        ] = True

    elif len(primary_profiles) != 1:

        for profile in proposed_profiles:

            profile["primary"] = False

    return proposed_profiles


def build_proposed_import_index():

    existing_index = load_import_index()

    grouped_records = (
        managed_presets_by_spool_id()
    )

    proposed_spools = {}

    for spool_id, records in (
        grouped_records.items()
    ):

        profiles = (
            proposed_profiles_for_spool(
                spool_id,
                records,
                existing_index
            )
        )

        if not profiles:

            continue

        proposed_spools[
            str(
                spool_id
            )
        ] = {
            "spool_id":
                str(
                    spool_id
                ),

            "profiles":
                profiles
        }

    managed_records = (
        scan_managed_preset_records()
    )

    duplicate_names = (
        duplicate_preset_names(
            managed_records
        )
    )

    return {
        "schema_version":
            IMPORT_INDEX_SCHEMA_VERSION,

        "generated_at":
            datetime.now().isoformat(
                timespec="seconds"
            ),

        "duplicate_preset_names":
            {
                preset_name: [
                    record.get(
                        "preset_file",
                        ""
                    )
                    for record in records
                ]

                for (
                    preset_name,
                    records
                ) in duplicate_names.items()
            },

        "spools":
            proposed_spools
    }


def validate_proposed_import_index(
    proposed_index,
    allow_empty=False
):

    errors = []
    warnings = []

    if not isinstance(
        proposed_index,
        dict
    ):

        errors.append(
            "The proposed index is not a dictionary."
        )

        return {
            "valid":
                False,

            "errors":
                errors,

            "warnings":
                warnings,

            "spool_count":
                0,

            "profile_count":
                0
        }

    schema_version = proposed_index.get(
        "schema_version"
    )

    if schema_version != (
        IMPORT_INDEX_SCHEMA_VERSION
    ):

        errors.append(
            "The proposed index has an unexpected "
            "schema version."
        )

    duplicate_names = proposed_index.get(
        "duplicate_preset_names",
        {}
    )

    if not isinstance(
        duplicate_names,
        dict
    ):

        duplicate_names = {}

    if duplicate_names:

        errors.append(
            "Duplicate internal preset names must "
            "be resolved before rebuilding."
        )

    spools_data = proposed_index.get(
        "spools",
        {}
    )

    if not isinstance(
        spools_data,
        dict
    ):

        errors.append(
            "The proposed index spools section "
            "is not a dictionary."
        )

        spools_data = {}

    if (
        not spools_data
        and
        not allow_empty
    ):

        errors.append(
            "No managed SpoolMan presets were found."
        )

    profile_count = 0

    for spool_id, spool_entry in (
        spools_data.items()
    ):

        expected_id = str(
            spool_id
        ).strip()

        if not expected_id:

            errors.append(
                "A proposed spool entry has "
                "an empty spool ID."
            )

            continue

        if not isinstance(
            spool_entry,
            dict
        ):

            errors.append(
                f"Spool {expected_id} has an "
                "invalid index entry."
            )

            continue

        entry_spool_id = str(
            spool_entry.get(
                "spool_id",
                ""
            )
        ).strip()

        if entry_spool_id != expected_id:

            errors.append(
                f"Spool {expected_id} has a "
                "mismatched spool_id property."
            )

        profiles = spool_entry.get(
            "profiles",
            []
        )

        if not isinstance(
            profiles,
            list
        ):

            errors.append(
                f"Spool {expected_id} has an "
                "invalid profiles list."
            )

            continue

        if not profiles:

            errors.append(
                f"Spool {expected_id} has no profiles."
            )

            continue

        profile_count += len(
            profiles
        )

        seen_files = set()
        seen_profile_ids = set()
        primary_count = 0

        for profile in profiles:

            if not isinstance(
                profile,
                dict
            ):

                errors.append(
                    f"Spool {expected_id} contains "
                    "an invalid profile entry."
                )

                continue

            preset_file = str(
                profile.get(
                    "preset_file",
                    ""
                )
            ).strip()

            preset_name = str(
                profile.get(
                    "preset_name",
                    ""
                )
            ).strip()

            profile_id = str(
                profile.get(
                    "profile_id",
                    ""
                )
            ).strip()

            if not preset_file:

                errors.append(
                    f"Spool {expected_id} contains "
                    "a profile without a filename."
                )

            if not preset_name:

                errors.append(
                    f"Spool {expected_id} contains "
                    "a profile without an internal name."
                )

            if not profile_id:

                errors.append(
                    f"Spool {expected_id} contains "
                    "a profile without a profile ID."
                )

            normalized_file = (
                preset_file.lower()
            )

            normalized_profile_id = (
                profile_id.lower()
            )

            if normalized_file in seen_files:

                errors.append(
                    f"Spool {expected_id} contains "
                    f"the file {preset_file} more than once."
                )

            else:

                seen_files.add(
                    normalized_file
                )

            if normalized_profile_id in (
                seen_profile_ids
            ):

                errors.append(
                    f"Spool {expected_id} contains "
                    f"duplicate profile ID {profile_id}."
                )

            else:

                seen_profile_ids.add(
                    normalized_profile_id
                )

            if profile.get(
                "primary",
                False
            ):

                primary_count += 1

        if len(profiles) == 1:

            if primary_count != 1:

                errors.append(
                    f"Spool {expected_id} has one "
                    "profile, but it is not primary."
                )

        elif primary_count == 0:

            warnings.append(
                f"Spool {expected_id} has multiple "
                "profiles without a primary profile."
            )

        elif primary_count > 1:

            errors.append(
                f"Spool {expected_id} has more than "
                "one primary profile."
            )

    if (
        profile_count == 0
        and
        not allow_empty
    ):

        errors.append(
            "The proposed index contains no profiles."
        )

    return {
        "valid":
            not errors,

        "errors":
            errors,

        "warnings":
            warnings,

        "spool_count":
            len(
                spools_data
            ),

        "profile_count":
            profile_count
    }


def format_proposed_index_validation(
    validation
):

    lines = []

    if validation.get(
        "valid",
        False
    ):

        lines.append(
            "The proposed schema-v2 index "
            "passed validation."
        )

    else:

        lines.append(
            "The proposed schema-v2 index "
            "failed validation."
        )

    lines.append(
        ""
    )

    lines.append(
        "Spool IDs: "
        +
        str(
            validation.get(
                "spool_count",
                0
            )
        )
    )

    lines.append(
        "Profiles: "
        +
        str(
            validation.get(
                "profile_count",
                0
            )
        )
    )

    errors = validation.get(
        "errors",
        []
    )

    warnings = validation.get(
        "warnings",
        []
    )

    if errors:

        lines.append(
            ""
        )

        lines.append(
            f"Errors: {len(errors)}"
        )

        for error in errors:

            lines.append(
                "  - "
                +
                str(
                    error
                )
            )

    if warnings:

        lines.append(
            ""
        )

        lines.append(
            f"Warnings: {len(warnings)}"
        )

        for warning in warnings:

            lines.append(
                "  - "
                +
                str(
                    warning
                )
            )

    return "\n".join(
        lines
    )


def validate_written_schema_v2_index(
    expected_index
):

    written_index = load_import_index()

    written_schema = (
        import_index_schema_version(
            written_index
        )
    )

    if written_schema != (
        IMPORT_INDEX_SCHEMA_VERSION
    ):

        return {
            "valid":
                False,

            "message":
                (
                    "The written index has the "
                    "wrong schema version."
                )
        }

    expected_spools = expected_index.get(
        "spools",
        {}
    )

    written_spools = written_index.get(
        "spools",
        {}
    )

    if not isinstance(
        expected_spools,
        dict
    ):

        expected_spools = {}

    if not isinstance(
        written_spools,
        dict
    ):

        return {
            "valid":
                False,

            "message":
                (
                    "The written index has an "
                    "invalid spools section."
                )
        }

    if set(
        expected_spools.keys()
    ) != set(
        written_spools.keys()
    ):

        return {
            "valid":
                False,

            "message":
                (
                    "The written index does not contain "
                    "the expected spool IDs."
                )
        }

    expected_profile_count = 0
    written_profile_count = 0

    for spool_entry in (
        expected_spools.values()
    ):

        profiles = spool_entry.get(
            "profiles",
            []
        )

        if isinstance(
            profiles,
            list
        ):

            expected_profile_count += len(
                profiles
            )

    for spool_entry in (
        written_spools.values()
    ):

        profiles = spool_entry.get(
            "profiles",
            []
        )

        if isinstance(
            profiles,
            list
        ):

            written_profile_count += len(
                profiles
            )

    if written_profile_count != (
        expected_profile_count
    ):

        return {
            "valid":
                False,

            "message":
                (
                    "The written index does not contain "
                    "the expected number of profiles."
                )
        }

    validation = (
        validate_proposed_import_index(
            written_index
        )
    )

    if not validation.get(
        "valid",
        False
    ):

        return {
            "valid":
                False,

            "message":
                format_proposed_index_validation(
                    validation
                )
        }

    return {
        "valid":
            True,

        "message":
            (
                "The written schema-v2 index "
                "passed validation."
            ),

        "spool_count":
            len(
                written_spools
            ),

        "profile_count":
            written_profile_count
    }


def format_proposed_import_index_preview(
    proposed_index
):

    lines = []

    lines.append(
        "Proposed SpoolMan Import Index"
    )

    lines.append(
        ""
    )

    lines.append(
        "Schema version: "
        +
        str(
            proposed_index.get(
                "schema_version",
                0
            )
        )
    )

    spools_data = proposed_index.get(
        "spools",
        {}
    )

    if not isinstance(
        spools_data,
        dict
    ):

        spools_data = {}

    duplicate_names = proposed_index.get(
        "duplicate_preset_names",
        {}
    )

    if not isinstance(
        duplicate_names,
        dict
    ):

        duplicate_names = {}

    total_profiles = 0
    multiple_profile_count = 0
    missing_primary_count = 0

    for spool_entry in spools_data.values():

        profiles = spool_entry.get(
            "profiles",
            []
        )

        if not isinstance(
            profiles,
            list
        ):

            continue

        total_profiles += len(
            profiles
        )

        if len(profiles) > 1:

            multiple_profile_count += 1

            primary_count = sum(
                1
                for profile in profiles
                if profile.get(
                    "primary",
                    False
                )
            )

            if primary_count != 1:

                missing_primary_count += 1

    lines.append(
        "Managed spool IDs: "
        +
        str(
            len(
                spools_data
            )
        )
    )

    lines.append(
        "Managed profiles: "
        +
        str(
            total_profiles
        )
    )

    lines.append(
        "Spools with multiple profiles: "
        +
        str(
            multiple_profile_count
        )
    )

    lines.append(
        "Multi-profile spools without one primary: "
        +
        str(
            missing_primary_count
        )
    )

    lines.append(
        "Duplicate internal preset names: "
        +
        str(
            len(
                duplicate_names
            )
        )
    )

    lines.append(
        ""
    )

    for spool_id in sorted(
        spools_data.keys(),
        key=lambda value: (
            int(value)
            if str(value).isdigit()
            else str(value)
        )
    ):

        spool_entry = spools_data[
            spool_id
        ]

        profiles = spool_entry.get(
            "profiles",
            []
        )

        lines.append(
            f"Spool {spool_id}:"
        )

        for profile in profiles:

            primary_marker = (
                " [Primary]"
                if profile.get(
                    "primary",
                    False
                )
                else ""
            )

            lines.append(
                "  - "
                +
                str(
                    profile.get(
                        "preset_file",
                        ""
                    )
                )
                +
                primary_marker
            )

    if duplicate_names:

        lines.append(
            ""
        )

        lines.append(
            "Warning: duplicate internal preset names"
        )

        for preset_name, preset_files in (
            duplicate_names.items()
        ):

            lines.append(
                f"  {preset_name}:"
            )

            for preset_file in preset_files:

                lines.append(
                    "    - "
                    +
                    str(
                        preset_file
                    )
                )

    lines.append(
        ""
    )

    lines.append(
        "This is a preview only."
    )

    lines.append(
        "The current index was not changed."
    )

    if duplicate_names:

        lines.append(
            ""
        )

        lines.append(
            "Resolve duplicate internal preset names "
            "before rebuilding the index."
        )

    return "\n".join(
        lines
    )


def full_backup_sha256(data):
    return hashlib.sha256(data).hexdigest()


def create_full_backup_bundle(reason="manual", enforce_retention=True):
    filament_dir = active_orca_filament_directory()
    if filament_dir is None or not Path(filament_dir).is_dir():
        return {"success": False, "message": "Select a valid Orca filament folder before creating a full backup."}

    preset_paths = sorted(Path(filament_dir).glob("*.json"), key=lambda item: item.name.lower())
    files = {}
    if SETTINGS_FILE.is_file():
        files["plugin/spoolman_settings.json"] = SETTINGS_FILE.read_bytes()
    if IMPORT_INDEX_FILE.is_file():
        files["plugin/spoolman_import_index.json"] = IMPORT_INDEX_FILE.read_bytes()
    for preset_path in preset_paths:
        files["presets/" + preset_path.name] = preset_path.read_bytes()

    for archive_name, file_bytes in files.items():
        parsed = json.loads(file_bytes.decode("utf-8"))
        if not isinstance(parsed, dict):
            raise ValueError(archive_name + " is not a JSON object.")

    FULL_BACKUP_DIR.mkdir(parents=True, exist_ok=True)
    timestamp = datetime.now().strftime("%Y-%m-%d_%H-%M-%S_%f")
    bundle_path = FULL_BACKUP_DIR / ("spoolman_full_backup_" + timestamp + ".zip")
    manifest = {
        "bundle_version": 1,
        "created_at": datetime.now().isoformat(timespec="seconds"),
        "plugin_version": PLUGIN_VERSION,
        "reason": str(reason or "manual"),
        "source_filament_folder": str(Path(filament_dir)),
        "preset_count": len(preset_paths),
        "settings_included": "plugin/spoolman_settings.json" in files,
        "import_index_included": "plugin/spoolman_import_index.json" in files,
        "files": {
            archive_name: {
                "size": len(file_bytes),
                "sha256": full_backup_sha256(file_bytes)
            }
            for archive_name, file_bytes in files.items()
        }
    }

    with zipfile.ZipFile(bundle_path, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("manifest.json", json.dumps(manifest, indent=2, sort_keys=True))
        for archive_name, file_bytes in files.items():
            archive.writestr(archive_name, file_bytes)

    validation = validate_full_backup_bundle(bundle_path)
    if not validation.get("valid", False):
        try:
            bundle_path.unlink()
        except Exception:
            pass
        return {"success": False, "message": "The full backup did not pass verification. " + validation.get("message", "")}

    if enforce_retention:
        backups = sorted(FULL_BACKUP_DIR.glob("spoolman_full_backup_*.zip"), key=lambda item: item.stat().st_mtime, reverse=True)
        for old_backup in backups[FULL_BACKUP_RETENTION:]:
            try:
                old_backup.unlink()
            except Exception:
                pass

    return {
        "success": True,
        "bundle_path": str(bundle_path),
        "preset_count": len(preset_paths),
        "message": "The full backup was created and verified successfully."
    }


def validate_full_backup_bundle(bundle_path):
    bundle_path = Path(bundle_path)
    result = {"valid": False, "path": str(bundle_path), "created_at": "", "preset_count": 0, "plugin_version": "", "message": "Invalid full backup."}
    try:
        if bundle_path.resolve().parent != FULL_BACKUP_DIR.resolve():
            raise ValueError("The archive is outside the managed full-backup folder.")
        with zipfile.ZipFile(bundle_path, "r") as archive:
            bad_member = archive.testzip()
            if bad_member is not None:
                raise ValueError("Corrupt ZIP member: " + bad_member)
            names = archive.namelist()
            if len(names) != len(set(names)):
                raise ValueError("The ZIP contains duplicate member names.")
            for name in names:
                member_path = Path(name)
                if member_path.is_absolute() or ".." in member_path.parts:
                    raise ValueError("Unsafe ZIP member: " + name)
            manifest = json.loads(archive.read("manifest.json").decode("utf-8"))
            if not isinstance(manifest, dict) or manifest.get("bundle_version") != 1:
                raise ValueError("The backup manifest is unsupported.")
            file_records = manifest.get("files", {})
            if not isinstance(file_records, dict):
                raise ValueError("The backup file manifest is invalid.")
            for archive_name, metadata in file_records.items():
                if archive_name not in names:
                    raise ValueError("Missing archived file: " + archive_name)
                file_bytes = archive.read(archive_name)
                if full_backup_sha256(file_bytes) != str(metadata.get("sha256", "")):
                    raise ValueError("Checksum mismatch: " + archive_name)
                parsed = json.loads(file_bytes.decode("utf-8"))
                if not isinstance(parsed, dict):
                    raise ValueError(archive_name + " is not a JSON object.")
            preset_names = [name for name in file_records if name.startswith("presets/") and name.endswith(".json")]
            if len(preset_names) != int(manifest.get("preset_count", -1)):
                raise ValueError("The preset count does not match the manifest.")
            result.update(valid=True, created_at=str(manifest.get("created_at", "")), preset_count=len(preset_names), plugin_version=str(manifest.get("plugin_version", "")), message="Valid full backup")
    except Exception as exc:
        result["message"] = str(exc)
    return result


def full_backup_information():
    backups = []
    if FULL_BACKUP_DIR.is_dir():
        for bundle_path in sorted(FULL_BACKUP_DIR.glob("spoolman_full_backup_*.zip"), key=lambda item: item.stat().st_mtime, reverse=True):
            record = validate_full_backup_bundle(bundle_path)
            record["name"] = bundle_path.name
            record["size"] = bundle_path.stat().st_size
            backups.append(record)
    return backups


def format_full_backup_report(backups):
    valid_count = len([backup for backup in backups if backup.get("valid", False)])
    lines = ["Full Backup Archives", "", "Backup folder:", str(FULL_BACKUP_DIR), "", "Archives: " + str(len(backups)), "Valid archives: " + str(valid_count)]
    for index, backup in enumerate(backups[:15], start=1):
        lines.extend(["", str(index) + ". " + backup.get("name", ""), "Valid: " + ("Yes" if backup.get("valid") else "No"), "Created: " + backup.get("created_at", ""), "Plugin version: " + backup.get("plugin_version", ""), "Presets: " + str(backup.get("preset_count", 0)), "Size: " + str(backup.get("size", 0)) + " bytes", "Status: " + backup.get("message", "")])
    lines.extend(["", "For transfer, copy a full-backup ZIP into this folder, restart OrcaSlicer, and use Restore Latest Valid Full Backup."])
    return "\n".join(lines)


def restore_latest_full_backup():
    valid_backups = [backup for backup in full_backup_information() if backup.get("valid", False)]
    if not valid_backups:
        return {"success": False, "message": "No valid full backup is available."}
    selected_path = Path(valid_backups[0]["path"])
    filament_dir = active_orca_filament_directory()
    if filament_dir is None or not Path(filament_dir).is_dir():
        return {"success": False, "message": "Select a valid destination Orca filament folder before restoring."}
    filament_dir = Path(filament_dir)

    safety = create_full_backup_bundle(reason="pre_full_restore", enforce_retention=False)
    if not safety.get("success", False):
        return {"success": False, "message": "The current installation could not be backed up before restore. " + safety.get("message", "")}

    original_settings = SETTINGS_FILE.read_bytes() if SETTINGS_FILE.is_file() else None
    original_index = IMPORT_INDEX_FILE.read_bytes() if IMPORT_INDEX_FILE.is_file() else None
    original_presets = {path.name: path.read_bytes() for path in filament_dir.glob("*.json")}

    try:
        with zipfile.ZipFile(selected_path, "r") as archive:
            manifest = json.loads(archive.read("manifest.json").decode("utf-8"))
            file_records = manifest.get("files", {})
            settings_data = None
            index_data = None
            preset_data = {}
            if "plugin/spoolman_settings.json" in file_records:
                settings_data = json.loads(archive.read("plugin/spoolman_settings.json").decode("utf-8"))
                settings_data["orca_filament_dir"] = str(filament_dir)
            if "plugin/spoolman_import_index.json" in file_records:
                index_data = json.loads(archive.read("plugin/spoolman_import_index.json").decode("utf-8"))
            for archive_name in file_records:
                if archive_name.startswith("presets/") and archive_name.endswith(".json"):
                    preset_name = Path(archive_name).name
                    if preset_name != archive_name.split("/", 1)[1]:
                        raise ValueError("An archived preset has an unsafe filename.")
                    preset_data[preset_name] = json.loads(archive.read(archive_name).decode("utf-8"))

        for existing_path in filament_dir.glob("*.json"):
            existing_path.unlink()
        for preset_name, preset in preset_data.items():
            temporary_path = filament_dir / (preset_name + ".restore.tmp")
            temporary_path.write_text(json.dumps(preset, indent=2), encoding="utf-8")
            json.loads(temporary_path.read_text(encoding="utf-8"))
            temporary_path.replace(filament_dir / preset_name)

        if settings_data is not None:
            save_settings(settings_data)
        elif SETTINGS_FILE.exists():
            SETTINGS_FILE.unlink()
        if index_data is not None:
            save_import_index(index_data)
        elif IMPORT_INDEX_FILE.exists():
            IMPORT_INDEX_FILE.unlink()

        if len(list(filament_dir.glob("*.json"))) != len(preset_data):
            raise ValueError("The restored preset count did not match the backup.")
    except Exception as exc:
        for path in filament_dir.glob("*.json"):
            try:
                path.unlink()
            except Exception:
                pass
        for preset_name, file_bytes in original_presets.items():
            (filament_dir / preset_name).write_bytes(file_bytes)
        if original_settings is None:
            if SETTINGS_FILE.exists(): SETTINGS_FILE.unlink()
        else:
            SETTINGS_FILE.write_bytes(original_settings)
        if original_index is None:
            if IMPORT_INDEX_FILE.exists(): IMPORT_INDEX_FILE.unlink()
        else:
            IMPORT_INDEX_FILE.write_bytes(original_index)
        return {"success": False, "message": "The full restore failed and the original files were rolled back.\n\n" + str(exc), "safety_backup_path": str(safety.get("bundle_path", ""))}

    return {"success": True, "backup_path": str(selected_path), "safety_backup_path": str(safety.get("bundle_path", "")), "preset_count": len(preset_data), "message": "The full backup was restored successfully. Restart OrcaSlicer to apply the restored settings and presets."}


def sanitized_diagnostic_log_excerpt(log_path, maximum_bytes=200000):

    log_path = Path(log_path)
    if not log_path.is_file():
        return ""

    try:
        raw_bytes = log_path.read_bytes()
        excerpt_bytes = raw_bytes[-maximum_bytes:]
        raw_text = excerpt_bytes.decode("utf-8", errors="replace")
    except Exception as exc:
        return "The diagnostic log excerpt could not be read: " + str(exc)

    settings = load_settings()
    configured_url = str(settings.get("spoolman_url", "") or "").strip()
    safe_server = diagnostic_spoolman_url(configured_url)

    sanitized_lines = []
    for line in raw_text.splitlines():
        safe_line = sanitized_log_text(line, maximum_length=4000)
        if configured_url:
            safe_line = safe_line.replace(configured_url, safe_server)
        sanitized_lines.append(safe_line)

    return "\n".join(sanitized_lines)


def create_diagnostic_export_bundle(include_error_logs=False):

    diagnostic = build_plugin_diagnostic_data()
    diagnostic_report = format_plugin_diagnostic_report(diagnostic)
    diagnostic_health = evaluate_plugin_diagnostic_health(diagnostic)

    DIAGNOSTIC_EXPORT_DIR.mkdir(parents=True, exist_ok=True)
    timestamp = datetime.now().strftime("%Y-%m-%d_%H-%M-%S")
    bundle_path = DIAGNOSTIC_EXPORT_DIR / (
        "spoolman_diagnostics_" + timestamp + ".zip"
    )

    counter = 2
    while bundle_path.exists():
        bundle_path = DIAGNOSTIC_EXPORT_DIR / (
            "spoolman_diagnostics_" + timestamp + "_" + str(counter) + ".zip"
        )
        counter += 1

    index_summary = {
        "index_file_exists": IMPORT_INDEX_FILE.exists(),
        "schema_version": diagnostic.get("schema_version"),
        "indexed_spool_count": diagnostic.get("indexed_spool_count", 0),
        "indexed_profile_count": diagnostic.get("indexed_profile_count", 0),
        "index_status_counts": diagnostic.get("index_status_counts", {}),
        "index_backup_count": diagnostic.get("backup_count", 0),
        "preset_backup_count": len(preset_backup_information())
    }

    manifest = {
        "bundle_version": 1,
        "created_at": datetime.now().isoformat(timespec="seconds"),
        "plugin_version": PLUGIN_VERSION,
        "health_status": diagnostic_health.get("status", "unknown"),
        "health_label": diagnostic_health.get("label", "Unknown"),
        "included_files": [
            "manifest.json",
            "diagnostic_report.txt",
            "index_summary.json"
        ],
        "error_log_excerpts_requested": bool(include_error_logs),
        "privacy_notes": [
            "Raw Settings were not included.",
            "Raw import-index data were not included.",
            "Orca preset contents were not included.",
            "Raw SpoolMan API responses were not included.",
            "Configured server information is sanitized in the diagnostic report.",
            "Local file paths may appear in diagnostic summaries and optional sanitized log excerpts."
        ]
    }

    log_files = []
    if include_error_logs:
        for source_path, archive_name in (
            (PLUGIN_ERROR_LOG_FILE, "errors_active_sanitized.txt"),
            (PLUGIN_PREVIOUS_ERROR_LOG_FILE, "errors_previous_sanitized.txt")
        ):
            excerpt = sanitized_diagnostic_log_excerpt(source_path)
            if excerpt:
                log_files.append((archive_name, excerpt))
                manifest["included_files"].append(archive_name)

    with zipfile.ZipFile(
        bundle_path,
        mode="w",
        compression=zipfile.ZIP_DEFLATED
    ) as archive:
        archive.writestr(
            "manifest.json",
            json.dumps(manifest, indent=2, sort_keys=True)
        )
        archive.writestr(
            "diagnostic_report.txt",
            diagnostic_report
        )
        archive.writestr(
            "index_summary.json",
            json.dumps(index_summary, indent=2, sort_keys=True)
        )
        for archive_name, excerpt in log_files:
            archive.writestr(archive_name, excerpt)

    with zipfile.ZipFile(bundle_path, mode="r") as archive:
        bad_member = archive.testzip()
        if bad_member is not None:
            raise RuntimeError(
                "The diagnostic ZIP verification failed for " + bad_member
            )
        archived_names = set(archive.namelist())
        missing_names = set(manifest["included_files"]) - archived_names
        if missing_names:
            raise RuntimeError(
                "The diagnostic ZIP is missing expected files: " +
                ", ".join(sorted(missing_names))
            )

    return {
        "success": True,
        "bundle_path": str(bundle_path),
        "included_files": manifest["included_files"],
        "include_error_logs": bool(include_error_logs),
        "message": "The diagnostic export bundle was created successfully."
    }


def build_plugin_diagnostic_data():

    settings = (
        load_settings()
    )

    configured_spoolman_url = str(
        settings.get(
            "spoolman_url",
            ""
        )
        or ""
    ).strip()

    spoolman_url_configured = bool(
        configured_spoolman_url
    )

    spoolman_url_valid = False

    if spoolman_url_configured:

        try:

            parsed_spoolman_url = (
                urllib.parse.urlsplit(
                    configured_spoolman_url
                )
            )

            spoolman_url_valid = bool(
                parsed_spoolman_url.scheme
                and
                parsed_spoolman_url.hostname
            )

        except Exception:

            spoolman_url_valid = False

    filament_dir = (
        active_orca_filament_directory()
    )

    filament_dir_exists = False

    filament_json_count = 0

    filament_scan_error = ""

    if filament_dir is not None:

        try:

            filament_dir_exists = (
                filament_dir.is_dir()
            )

            if filament_dir_exists:

                filament_json_count = len(
                    list(
                        filament_dir.glob(
                            "*.json"
                        )
                    )
                )

        except Exception as exc:

            filament_scan_error = str(
                exc
            )

    index_exists = (
        IMPORT_INDEX_FILE.exists()
    )

    index_data = (
        load_import_index()
    )

    schema_version = (
        import_index_schema_version(
            index_data
        )
    )

    indexed_spool_count = 0

    indexed_profile_count = 0

    index_status_counts = {}

    spools_data = {}

    if schema_version >= 2:

        possible_spools_data = (
            index_data.get(
                "spools",
                {}
            )
        )

        if isinstance(
            possible_spools_data,
            dict
        ):

            spools_data = (
                possible_spools_data
            )

    indexed_spool_count = len(
        spools_data
    )

    for spool_id in spools_data.keys():

        profiles = (
            import_index_profiles_for_spool(
                index_data,
                spool_id
            )
        )

        indexed_profile_count += len(
            profiles
        )

        for profile in profiles:

            validation = (
                validate_index_profile_entry(
                    spool_id,
                    profile,
                    index_data=index_data
                )
            )

            validation_status = str(
                validation.get(
                    "status",
                    "invalid"
                )
                or "invalid"
            )

            index_status_counts[
                validation_status
            ] = (
                index_status_counts.get(
                    validation_status,
                    0
                )
                +
                1
            )

    backup_count = 0

    backup_scan_error = ""

    try:

        if IMPORT_INDEX_BACKUP_DIR.is_dir():

            backup_count = len(
                [
                    backup_path
                    for backup_path
                    in IMPORT_INDEX_BACKUP_DIR.glob(
                        "*.json"
                    )
                    if backup_path.is_file()
                ]
            )

    except Exception as exc:

        backup_scan_error = str(
            exc
        )

    management_data = (
        primary_profile_selection_data()
    )

    management_spool_count = len(
        management_data
    )

    management_missing_count = sum(
        int(
            spool_entry.get(
                "missing_profile_count",
                0
            )
            or 0
        )
        for spool_entry in management_data
    )

    management_moved_count = sum(
        int(
            spool_entry.get(
                "moved_profile_count",
                0
            )
            or 0
        )
        for spool_entry in management_data
    )

    management_warning_count = sum(
        int(
            spool_entry.get(
                "other_warning_profile_count",
                0
            )
            or 0
        )
        for spool_entry in management_data
    )

    environment_information = (
        plugin_environment_information()
    )

    return {
        "plugin_version":
            PLUGIN_VERSION,

        "host_environment":
            environment_information,

        "generated_at":
            datetime.now().isoformat(
                timespec="seconds"
            ),

        "spoolman_url":
            diagnostic_spoolman_url(
                configured_spoolman_url
            ),

        "spoolman_url_configured":
            spoolman_url_configured,

        "spoolman_url_valid":
            spoolman_url_valid,

        "filament_dir":
            (
                str(
                    filament_dir
                )
                if filament_dir is not None
                else "Not configured"
            ),

        "filament_dir_exists":
            filament_dir_exists,

        "filament_json_count":
            filament_json_count,

        "filament_scan_error":
            filament_scan_error,

        "folder_resolution_status":
            str(
                LIVE_FILAMENT_DIR_RESULT.get(
                    "status",
                    "unknown"
                )
            ),

        "folder_resolution_message":
            str(
                LIVE_FILAMENT_DIR_RESULT.get(
                    "message",
                    ""
                )
                or ""
            ),

        "index_file":
            str(
                IMPORT_INDEX_FILE
            ),

        "index_exists":
            index_exists,

        "schema_version":
            schema_version,

        "indexed_spool_count":
            indexed_spool_count,

        "indexed_profile_count":
            indexed_profile_count,

        "index_status_counts":
            index_status_counts,

        "backup_directory":
            str(
                IMPORT_INDEX_BACKUP_DIR
            ),

        "backup_count":
            backup_count,

        "backup_scan_error":
            backup_scan_error,

        "management_spool_count":
            management_spool_count,

        "management_missing_count":
            management_missing_count,

        "management_moved_count":
            management_moved_count,

        "management_warning_count":
            management_warning_count,
        "update_channel": settings.get("update_channel", "stable"),
        "automatic_update_checks": settings.get("automatic_update_checks", True),
        "last_update_check_at": settings.get("last_update_check_at", ""),
        "last_update_check_status": settings.get("last_update_check_status", "never"),
        "last_update_check_version": settings.get("last_update_check_version", "")
    }


def evaluate_plugin_diagnostic_health(
    diagnostic
):

    configuration_issues = []

    attention_issues = []

    if not diagnostic.get(
        "spoolman_url_configured",
        False
    ):

        configuration_issues.append(
            "The SpoolMan server URL is not configured."
        )

    elif not diagnostic.get(
        "spoolman_url_valid",
        False
    ):

        configuration_issues.append(
            "The configured SpoolMan server URL is invalid."
        )

    filament_dir = str(
        diagnostic.get(
            "filament_dir",
            ""
        )
        or ""
    ).strip()

    if (
        not filament_dir
        or
        filament_dir == "Not configured"
    ):

        configuration_issues.append(
            "An Orca filament folder is not configured."
        )

    elif not diagnostic.get(
        "filament_dir_exists",
        False
    ):

        configuration_issues.append(
            "The configured Orca filament folder is unavailable."
        )

    filament_scan_error = str(
        diagnostic.get(
            "filament_scan_error",
            ""
        )
        or ""
    ).strip()

    if filament_scan_error:

        attention_issues.append(
            "The Orca filament folder could not be scanned completely."
        )

    backup_scan_error = str(
        diagnostic.get(
            "backup_scan_error",
            ""
        )
        or ""
    ).strip()

    if backup_scan_error:

        attention_issues.append(
            "The index backup directory could not be scanned completely."
        )

    index_exists = bool(
        diagnostic.get(
            "index_exists",
            False
        )
    )

    indexed_profile_count = int(
        diagnostic.get(
            "indexed_profile_count",
            0
        )
        or 0
    )

    filament_json_count = int(
        diagnostic.get(
            "filament_json_count",
            0
        )
        or 0
    )

    schema_version = int(
        diagnostic.get(
            "schema_version",
            0
        )
        or 0
    )

    if index_exists:

        if schema_version != (
            IMPORT_INDEX_SCHEMA_VERSION
        ):

            attention_issues.append(
                (
                    "The import index schema version "
                    "does not match the current plugin."
                )
            )

    elif filament_json_count > 0:

        attention_issues.append(
            (
                "The import index is missing while "
                "JSON presets exist in the active "
                "Orca filament folder."
            )
        )

    status_counts = diagnostic.get(
        "index_status_counts",
        {}
    )

    if not isinstance(
        status_counts,
        dict
    ):

        status_counts = {}

    missing_count = int(
        status_counts.get(
            "missing",
            0
        )
        or 0
    )

    moved_count = int(
        status_counts.get(
            "moved_or_renamed",
            0
        )
        or 0
    )

    ambiguous_count = int(
        status_counts.get(
            "ambiguous",
            0
        )
        or 0
    )

    unmanaged_count = int(
        status_counts.get(
            "unmanaged",
            0
        )
        or 0
    )

    mismatch_count = int(
        status_counts.get(
            "id_mismatch",
            0
        )
        or 0
    )

    invalid_count = int(
        status_counts.get(
            "invalid",
            0
        )
        or 0
    )

    if missing_count > 0:

        attention_issues.append(
            (
                str(
                    missing_count
                )
                +
                " indexed profile"
                +
                (
                    ""
                    if missing_count == 1
                    else "s"
                )
                +
                " confirmed missing."
            )
        )

    if moved_count > 0:

        attention_issues.append(
            (
                str(
                    moved_count
                )
                +
                " indexed profile"
                +
                (
                    ""
                    if moved_count == 1
                    else "s"
                )
                +
                " may need relinking."
            )
        )

    review_count = (
        ambiguous_count
        +
        unmanaged_count
        +
        mismatch_count
        +
        invalid_count
    )

    if review_count > 0:

        attention_issues.append(
            (
                str(
                    review_count
                )
                +
                " indexed profile"
                +
                (
                    ""
                    if review_count == 1
                    else "s"
                )
                +
                " require manual review."
            )
        )

    if configuration_issues:

        return {
            "status":
                "configuration_required",

            "label":
                "Configuration required",

            "summary":
                (
                    "The plugin requires configuration "
                    "before normal importing and profile "
                    "management can be used."
                ),

            "configuration_issues":
                configuration_issues,

            "attention_issues":
                attention_issues
        }

    if attention_issues:

        return {
            "status":
                "attention_needed",

            "label":
                "Attention needed",

            "summary":
                (
                    "The plugin is configured, but one "
                    "or more local index or profile issues "
                    "require review."
                ),

            "configuration_issues":
                configuration_issues,

            "attention_issues":
                attention_issues
        }

    return {
        "status":
            "healthy",

        "label":
            "Healthy",

        "summary":
            (
                "The plugin configuration and local "
                "indexed-profile state passed the "
                "diagnostic checks."
            ),

        "configuration_issues":
            [],

        "attention_issues":
            []
    }


def format_plugin_diagnostic_report(
    diagnostic
):

    lines = []

    health = (
        evaluate_plugin_diagnostic_health(
            diagnostic
        )
    )

    lines.append(
        "SpoolMan Importer Diagnostic Report"
    )

    lines.append(
        ""
    )

    lines.append(
        "Overall health: "
        +
        str(
            health.get(
                "label",
                "Unknown"
            )
        )
    )

    lines.append(
        str(
            health.get(
                "summary",
                ""
            )
        )
    )

    configuration_issues = health.get(
        "configuration_issues",
        []
    )

    if not isinstance(
        configuration_issues,
        list
    ):

        configuration_issues = []

    attention_issues = health.get(
        "attention_issues",
        []
    )

    if not isinstance(
        attention_issues,
        list
    ):

        attention_issues = []

    if configuration_issues:

        lines.append(
            ""
        )

        lines.append(
            "Configuration issues:"
        )

        for issue in configuration_issues:

            lines.append(
                "  - "
                +
                str(
                    issue
                )
            )

    if attention_issues:

        lines.append(
            ""
        )

        lines.append(
            "Items requiring attention:"
        )

        for issue in attention_issues:

            lines.append(
                "  - "
                +
                str(
                    issue
                )
            )

    lines.append(
        ""
    )

    lines.append(
        (
            "Network connectivity was not tested by "
            "this local diagnostic report."
        )
    )

    lines.append(
        ""
    )

    lines.append(
        "Plugin version: "
        +
        str(
            diagnostic.get(
                "plugin_version",
                ""
            )
        )
    )

    lines.append(
        "Generated at: "
        +
        str(
            diagnostic.get(
                "generated_at",
                ""
            )
        )
    )

    environment = diagnostic.get("host_environment", {})
    if not isinstance(environment, dict):
        environment = {}
    host_info = environment.get("orca", {})
    if not isinstance(host_info, dict):
        host_info = {}
    capabilities = environment.get("capabilities", {})
    if not isinstance(capabilities, dict):
        capabilities = {}

    lines.extend([
        "",
        "OrcaSlicer Host Environment",
        "  Host information API: " + (
            "Available" if host_info.get("available", False) else "Unavailable"
        ),
        "  OrcaSlicer version: " + str(host_info.get("version", "Unknown")),
        "  Build: " + str(host_info.get("build", "") or "Not reported"),
        "  Channel: " + str(host_info.get("channel", "") or "Not reported"),
        "  UI language: " + str(host_info.get("language", "") or "Not reported"),
        "  Operating system: " + str(environment.get("operating_system", "Unknown")),
        "  Architecture: " + str(environment.get("architecture", "Unknown")),
        "  Python runtime: " + str(environment.get("python_version", "Unknown")),
        "  Plugin file: " + str(environment.get("plugin_file", "Unknown")),
        "",
        "Host Capability Availability",
        "  Page capabilities: " + ("Yes" if capabilities.get("pages") else "No"),
        "  App information: " + ("Yes" if capabilities.get("app_info") else "No"),
        "  Local preset-bundle reload: " + (
            "Yes" if capabilities.get("preset_bundle_reload") else "No"
        ),
        "  Host UI messages: " + ("Yes" if capabilities.get("ui_message") else "No"),
        "  External browser launcher: " + (
            "Yes" if capabilities.get("external_browser") else "No"
        )
    ])

    host_error = str(host_info.get("error", "") or "").strip()
    if host_error:
        lines.append("  Host information error: " + host_error)

    lines.append(
        ""
    )

    lines.append(
        "Connection"
    )

    lines.append(
        "  SpoolMan server: "
        +
        str(
            diagnostic.get(
                "spoolman_url",
                "Not configured"
            )
        )
    )

    lines.append(
        ""
    )

    lines.append(
        "OrcaSlicer Filament Folder"
    )

    lines.append(
        "  Active folder: "
        +
        str(
            diagnostic.get(
                "filament_dir",
                "Not configured"
            )
        )
    )

    lines.append(
        "  Folder exists: "
        +
        (
            "Yes"
            if diagnostic.get(
                "filament_dir_exists",
                False
            )
            else "No"
        )
    )

    lines.append(
        "  JSON preset files: "
        +
        str(
            diagnostic.get(
                "filament_json_count",
                0
            )
        )
    )

    lines.append(
        "  Resolution status: "
        +
        str(
            diagnostic.get(
                "folder_resolution_status",
                "unknown"
            )
        )
    )

    folder_message = str(
        diagnostic.get(
            "folder_resolution_message",
            ""
        )
        or ""
    ).strip()

    if folder_message:

        lines.append(
            "  Resolution message: "
            +
            folder_message
        )

    filament_scan_error = str(
        diagnostic.get(
            "filament_scan_error",
            ""
        )
        or ""
    ).strip()

    if filament_scan_error:

        lines.append(
            "  Folder scan error: "
            +
            filament_scan_error
        )

    lines.append(
        ""
    )

    lines.append(
        "Import Index"
    )

    lines.append(
        "  Index file: "
        +
        str(
            diagnostic.get(
                "index_file",
                ""
            )
        )
    )

    lines.append(
        "  Index exists: "
        +
        (
            "Yes"
            if diagnostic.get(
                "index_exists",
                False
            )
            else "No"
        )
    )

    lines.append(
        "  Schema version: "
        +
        str(
            diagnostic.get(
                "schema_version",
                0
            )
        )
    )

    lines.append(
        "  Indexed spool IDs: "
        +
        str(
            diagnostic.get(
                "indexed_spool_count",
                0
            )
        )
    )

    lines.append(
        "  Indexed profiles: "
        +
        str(
            diagnostic.get(
                "indexed_profile_count",
                0
            )
        )
    )

    status_counts = diagnostic.get(
        "index_status_counts",
        {}
    )

    if not isinstance(
        status_counts,
        dict
    ):

        status_counts = {}

    lines.append(
        ""
    )

    lines.append(
        "Profile Validation Status"
    )

    if status_counts:

        for status in sorted(
            status_counts.keys()
        ):

            lines.append(
                "  "
                +
                str(
                    status
                )
                +
                ": "
                +
                str(
                    status_counts.get(
                        status,
                        0
                    )
                )
            )

    else:

        lines.append(
            "  No indexed profiles were found."
        )

    lines.append(
        ""
    )

    lines.append(
        "Indexed Profile Management"
    )

    lines.append(
        "  Spools shown by management data: "
        +
        str(
            diagnostic.get(
                "management_spool_count",
                0
            )
        )
    )

    lines.append(
        "  Missing profiles: "
        +
        str(
            diagnostic.get(
                "management_missing_count",
                0
            )
        )
    )

    lines.append(
        "  Moved or renamed profiles: "
        +
        str(
            diagnostic.get(
                "management_moved_count",
                0
            )
        )
    )

    lines.append(
        "  Needs review: "
        +
        str(
            diagnostic.get(
                "management_warning_count",
                0
            )
        )
    )

    lines.append(
        ""
    )

    lines.append(
        "Index Backups"
    )

    lines.append(
        "  Backup directory: "
        +
        str(
            diagnostic.get(
                "backup_directory",
                ""
            )
        )
    )

    lines.append(
        "  Backup files: "
        +
        str(
            diagnostic.get(
                "backup_count",
                0
            )
        )
    )

    backup_scan_error = str(
        diagnostic.get(
            "backup_scan_error",
            ""
        )
        or ""
    ).strip()

    if backup_scan_error:

        lines.append(
            "  Backup scan error: "
            +
            backup_scan_error
        )

    lines.append(
        ""
    )

    lines.append(
        "This diagnostic report was read-only."
    )

    lines.append(
        (
            "No Settings, import-index, backup, or "
            "Orca preset file was changed."
        )
    )

    return "\n".join(
        lines
    )


def format_import_index_scan_report(
    report
):

    lines = []

    lines.append(
        "SpoolMan Import Index Scan"
    )

    lines.append(
        ""
    )

    lines.append(
        "Index schema version: "
        +
        str(
            report.get(
                "schema_version",
                0
            )
        )
    )

    lines.append(
        "Managed profiles found: "
        +
        str(
            report.get(
                "managed_profile_count",
                0
            )
        )
    )

    lines.append(
        "Managed spool IDs found: "
        +
        str(
            report.get(
                "managed_spool_count",
                0
            )
        )
    )

    lines.append(
        "Indexed spool IDs: "
        +
        str(
            report.get(
                "indexed_spool_count",
                0
            )
        )
    )

    multiple_profile_ids = report.get(
        "multiple_profile_spool_ids",
        []
    )

    lines.append(
        ""
    )

    lines.append(
        "Spools with multiple managed profiles: "
        +
        str(
            len(
                multiple_profile_ids
            )
        )
    )

    if multiple_profile_ids:

        for spool_id in multiple_profile_ids:

            records = (
                report.get(
                    "records_by_spool_id",
                    {}
                ).get(
                    spool_id,
                    []
                )
            )

            lines.append(
                f"  Spool {spool_id}:"
            )

            for record in records:

                lines.append(
                    "    - "
                    +
                    str(
                        record.get(
                            "preset_file",
                            ""
                        )
                    )
                )

    unindexed_ids = report.get(
        "unindexed_spool_ids",
        []
    )

    lines.append(
        ""
    )

    lines.append(
        "Managed spools not in index: "
        +
        str(
            len(
                unindexed_ids
            )
        )
    )

    for spool_id in unindexed_ids:

        lines.append(
            f"  - Spool {spool_id}"
        )

    missing_ids = report.get(
        "indexed_without_managed_files",
        []
    )

    lines.append(
        ""
    )

    lines.append(
        "Indexed spools without managed files: "
        +
        str(
            len(
                missing_ids
            )
        )
    )

    for spool_id in missing_ids:

        lines.append(
            f"  - Spool {spool_id}"
        )

    duplicate_names = report.get(
        "duplicate_preset_names",
        {}
    )

    lines.append(
        ""
    )

    lines.append(
        "Duplicate internal preset names: "
        +
        str(
            len(
                duplicate_names
            )
        )
    )

    for preset_name, records in (
        duplicate_names.items()
    ):

        lines.append(
            f"  {preset_name}:"
        )

        for record in records:

            lines.append(
                "    - "
                +
                str(
                    record.get(
                        "preset_file",
                        ""
                    )
                )
            )

    lines.append(
        ""
    )

    lines.append(
        "This was a read-only scan."
    )

    lines.append(
        "No index or preset files were changed."
    )

    return "\n".join(
        lines
    )


def save_import_index(
    index_data
):

    if not isinstance(
        index_data,
        dict
    ):

        raise ValueError(
            "Import index data must be a dictionary."
        )

    temporary_path = (
        IMPORT_INDEX_FILE.with_suffix(
            ".json.tmp"
        )
    )

    temporary_path.write_text(
        json.dumps(
            index_data,
            indent=2,
            sort_keys=True
        ),
        encoding="utf-8"
    )

    temporary_path.replace(
        IMPORT_INDEX_FILE
    )


def backup_import_index():

    if not IMPORT_INDEX_FILE.exists():

        return {
            "success":
                False,

            "backup_path":
                None,

            "message":
                (
                    "No import index exists to back up."
                )
        }

    IMPORT_INDEX_BACKUP_DIR.mkdir(
        parents=True,
        exist_ok=True
    )

    timestamp = datetime.now().strftime(
        "%Y-%m-%d_%H-%M-%S"
    )

    backup_path = (
        IMPORT_INDEX_BACKUP_DIR /
        (
            "spoolman_import_index_"
            +
            timestamp
            +
            ".json"
        )
    )

    counter = 2

    while backup_path.exists():

        backup_path = (
            IMPORT_INDEX_BACKUP_DIR /
            (
                "spoolman_import_index_"
                +
                timestamp
                +
                f"_{counter}.json"
            )
        )

        counter += 1

    try:

        index_bytes = (
            IMPORT_INDEX_FILE.read_bytes()
        )

        backup_path.write_bytes(
            index_bytes
        )

    except Exception as exc:

        return {
            "success":
                False,

            "backup_path":
                None,

            "message":
                (
                    "The import index could not "
                    "be backed up.\n\n"
                    +
                    str(
                        exc
                    )
                )
        }

    return {
        "success":
            True,

        "backup_path":
            backup_path,

        "message":
            (
                "The import index was backed up "
                "successfully."
            )
    }


def import_index_backup_information():

    backups = []

    if not IMPORT_INDEX_BACKUP_DIR.is_dir():
        return backups

    try:
        backup_directory = IMPORT_INDEX_BACKUP_DIR.resolve()
    except Exception:
        return backups

    for backup_path in sorted(
        IMPORT_INDEX_BACKUP_DIR.glob("spoolman_import_index_*.json"),
        key=lambda item: item.stat().st_mtime,
        reverse=True
    ):
        try:
            resolved_path = backup_path.resolve()
            if resolved_path.parent != backup_directory:
                continue

            index_data = json.loads(
                resolved_path.read_text(encoding="utf-8")
            )

            if not isinstance(index_data, dict):
                raise ValueError("The backup root is not a JSON object.")

            spools = index_data.get("spools", {})
            if not isinstance(spools, dict):
                raise ValueError("The backup spool collection is invalid.")

            profile_count = 0
            for spool_record in spools.values():
                if isinstance(spool_record, dict):
                    profiles = spool_record.get("profiles", [])
                    if isinstance(profiles, list):
                        profile_count += len(profiles)

            backups.append({
                "backup_path": str(resolved_path),
                "file_name": resolved_path.name,
                "size": resolved_path.stat().st_size,
                "modified_at": datetime.fromtimestamp(
                    resolved_path.stat().st_mtime
                ).isoformat(timespec="seconds"),
                "schema_version": index_data.get("schema_version"),
                "spool_count": len(spools),
                "profile_count": profile_count,
                "valid": True,
                "message": "The backup is valid JSON with an index spool collection."
            })

        except Exception as exc:
            backups.append({
                "backup_path": str(backup_path),
                "file_name": backup_path.name,
                "size": backup_path.stat().st_size if backup_path.exists() else 0,
                "modified_at": datetime.fromtimestamp(
                    backup_path.stat().st_mtime
                ).isoformat(timespec="seconds") if backup_path.exists() else "",
                "schema_version": None,
                "spool_count": 0,
                "profile_count": 0,
                "valid": False,
                "message": "Invalid backup: " + str(exc)
            })

    return backups


def format_import_index_backup_report(backups):

    valid_backups = [backup for backup in backups if backup.get("valid", False)]
    lines = [
        "Import Index Backups",
        "",
        "Backup folder:",
        str(IMPORT_INDEX_BACKUP_DIR),
        "",
        "Backup files: " + str(len(backups)),
        "Valid backups: " + str(len(valid_backups))
    ]

    for index, backup in enumerate(backups[:20], start=1):
        lines.extend([
            "",
            str(index) + ". " + backup.get("file_name", "Unknown backup"),
            "Valid: " + ("Yes" if backup.get("valid", False) else "No"),
            "Modified: " + backup.get("modified_at", ""),
            "File size: " + str(backup.get("size", 0)) + " bytes",
            "Schema version: " + str(backup.get("schema_version", "Unknown")),
            "Spool IDs: " + str(backup.get("spool_count", 0)),
            "Profiles: " + str(backup.get("profile_count", 0)),
            "Status: " + backup.get("message", "")
        ])

    if len(backups) > 20:
        lines.extend(["", str(len(backups) - 20) + " additional backup(s) are not shown."])

    lines.extend([
        "",
        "Restore Latest Valid Index Backup selects only a validated file from this managed backup folder.",
        "The active index is backed up again before any restore."
    ])

    return "\n".join(lines)


def restore_latest_valid_import_index_backup():

    valid_backups = [
        backup
        for backup in import_index_backup_information()
        if backup.get("valid", False)
    ]

    if not valid_backups:
        return {
            "success": False,
            "message": "No valid import-index backups are available."
        }

    selected_backup = Path(valid_backups[0]["backup_path"])

    current_backup = None
    if IMPORT_INDEX_FILE.exists():
        current_backup = backup_import_index()
        if not current_backup.get("success", False):
            return {
                "success": False,
                "message": "The active import index could not be backed up before restore. " + current_backup.get("message", "")
            }

    try:
        backup_data = json.loads(
            selected_backup.read_text(encoding="utf-8")
        )
        if not isinstance(backup_data, dict):
            raise ValueError("The selected backup root is not a JSON object.")
        spools = backup_data.get("spools", {})
        if not isinstance(spools, dict):
            raise ValueError("The selected backup spool collection is invalid.")

        save_import_index(backup_data)

        restored_data = json.loads(
            IMPORT_INDEX_FILE.read_text(encoding="utf-8")
        )
        if restored_data != backup_data:
            raise ValueError("The restored index did not match the selected backup.")

    except Exception as exc:
        rollback_path = (
            current_backup.get("backup_path")
            if isinstance(current_backup, dict)
            else None
        )
        if rollback_path:
            restore_import_index_backup(rollback_path)
        return {
            "success": False,
            "message": "The import-index restore failed and the prior index was restored when possible. " + str(exc)
        }

    return {
        "success": True,
        "restored_backup_path": str(selected_backup),
        "pre_restore_backup_path": str((current_backup or {}).get("backup_path", "")),
        "spool_count": len(backup_data.get("spools", {})),
        "message": "The latest valid import-index backup was restored successfully."
    }


def restore_import_index_backup(
    backup_path
):

    if backup_path is None:

        return {
            "success":
                False,

            "message":
                "No backup path was provided."
        }

    backup_path = Path(
        backup_path
    )

    if not backup_path.exists():

        return {
            "success":
                False,

            "message":
                "The import index backup does not exist."
        }

    try:
        resolved_backup = backup_path.resolve()
        resolved_directory = IMPORT_INDEX_BACKUP_DIR.resolve()
    except Exception as exc:
        return {"success": False, "message": "The backup path could not be verified. " + str(exc)}

    if resolved_backup.parent != resolved_directory:
        return {"success": False, "message": "The backup is outside the managed index backup directory."}

    try:

        backup_data = json.loads(
            resolved_backup.read_text(encoding="utf-8")
        )
        if not isinstance(backup_data, dict) or not isinstance(backup_data.get("spools", {}), dict):
            raise ValueError("The backup is not a valid import-index structure.")

        backup_bytes = (
            resolved_backup.read_bytes()
        )

        temporary_path = (
            IMPORT_INDEX_FILE.with_suffix(
                ".restore.tmp"
            )
        )

        temporary_path.write_bytes(
            backup_bytes
        )

        temporary_path.replace(
            IMPORT_INDEX_FILE
        )

    except Exception as exc:

        return {
            "success":
                False,

            "message":
                (
                    "The import index backup could "
                    "not be restored.\n\n"
                    +
                    str(
                        exc
                    )
                )
        }

    return {
        "success":
            True,

        "message":
            (
                "The previous import index was restored."
            )
    }


def rebuild_import_index():

    filament_dir = (
        active_orca_filament_directory()
    )

    if filament_dir is None:

        return {
            "success":
                False,

            "status":
                "orca_folder_not_configured",

            "message":
                LIVE_FILAMENT_DIR_RESULT.get(
                    "message",
                    (
                        "Select an Orca filament folder "
                        "before rebuilding the import index."
                    )
                ),

            "backup_path":
                None
        }

    proposed_index = (
        build_proposed_import_index()
    )

    validation = (
        validate_proposed_import_index(
            proposed_index
        )
    )

    if not validation.get(
        "valid",
        False
    ):

        return {
            "success":
                False,

            "status":
                "validation_failed",

            "message":
                format_proposed_index_validation(
                    validation
                ),

            "backup_path":
                None
        }

    backup_result = backup_import_index()

    backup_path = backup_result.get(
        "backup_path"
    )

    if IMPORT_INDEX_FILE.exists():

        if not backup_result.get(
            "success",
            False
        ):

            return {
                "success":
                    False,

                "status":
                    "backup_failed",

                "message":
                    backup_result.get(
                        "message",
                        (
                            "The existing index could "
                            "not be backed up."
                        )
                    ),

                "backup_path":
                    None
            }

    try:

        save_import_index(
            proposed_index
        )

    except Exception as exc:

        return {
            "success":
                False,

            "status":
                "write_failed",

            "message":
                (
                    "The schema-v2 index could "
                    "not be written.\n\n"
                    +
                    str(
                        exc
                    )
                ),

            "backup_path":
                backup_path
        }

    written_validation = (
        validate_written_schema_v2_index(
            proposed_index
        )
    )

    if not written_validation.get(
        "valid",
        False
    ):

        restore_result = (
            restore_import_index_backup(
                backup_path
            )
        )

        message_parts = [
            (
                "The rebuilt index failed "
                "post-write validation."
            ),
            "",
            written_validation.get(
                "message",
                ""
            )
        ]

        if backup_path is not None:

            message_parts.extend([
                "",
                (
                    "Automatic restore: "
                    +
                    (
                        "successful"
                        if restore_result.get(
                            "success",
                            False
                        )
                        else "failed"
                    )
                )
            ])

        return {
            "success":
                False,

            "status":
                "post_write_validation_failed",

            "message":
                "\n".join(
                    message_parts
                ),

            "backup_path":
                backup_path
        }

    return {
        "success":
            True,

        "status":
            "rebuilt",

        "message":
            (
                "The import index was rebuilt "
                "successfully."
            ),

        "backup_path":
            backup_path,

        "spool_count":
            written_validation.get(
                "spool_count",
                0
            ),

        "profile_count":
            written_validation.get(
                "profile_count",
                0
            ),

        "warnings":
            validation.get(
                "warnings",
                []
            )
    }


def build_import_index_entry(
    spool,
    preset_path,
    preset_name
):

    spool_id = str(
        spool.get(
            "id",
            ""
        )
    ).strip()

    return {
        "spool_id":
            spool_id,

        "preset_name":
            str(
                preset_name
            ),

        "preset_file":
            preset_path.name,

        "imported_at":
            datetime.now().isoformat(
                timespec="seconds"
            ),

        "spoolman_registered":
            str(
                spool.get(
                    "registered",
                    ""
                )
                or ""
            ),

        "spoolman_first_used":
            str(
                spool.get(
                    "first_used",
                    ""
                )
                or ""
            ),

        "managed":
            True
    }


def build_schema_v2_profile_entry(
    spool,
    preset_path,
    preset_name,
    primary=False
):

    return {
        "profile_id":
            preset_path.name.lower(),

        "preset_name":
            str(
                preset_name
            ),

        "preset_file":
            preset_path.name,

        "imported_at":
            datetime.now().isoformat(
                timespec="seconds"
            ),

        "spoolman_registered":
            str(
                spool.get(
                    "registered",
                    ""
                )
                or ""
            ),

        "spoolman_first_used":
            str(
                spool.get(
                    "first_used",
                    ""
                )
                or ""
            ),

        "managed":
            True,

        "primary":
            bool(
                primary
            )
    }


def find_profile_index(
    profiles,
    preset_file
):

    expected_file = str(
        preset_file
    ).strip().lower()

    if not expected_file:

        return None

    for position, profile in enumerate(
        profiles
    ):

        if not isinstance(
            profile,
            dict
        ):

            continue

        profile_file = str(
            profile.get(
                "preset_file",
                ""
            )
        ).strip().lower()

        if profile_file == expected_file:

            return position

    return None


def record_import_in_schema_v2_index(
    index_data,
    spool,
    preset_path,
    preset_name
):

    spool_id = str(
        spool.get(
            "id",
            ""
        )
    ).strip()

    if not spool_id:

        return False

    spools_data = index_data.setdefault(
        "spools",
        {}
    )

    if not isinstance(
        spools_data,
        dict
    ):

        raise ValueError(
            "The schema-v2 spools section "
            "must be a dictionary."
        )

    spool_entry = spools_data.setdefault(
        spool_id,
        {
            "spool_id":
                spool_id,

            "profiles":
                []
        }
    )

    if not isinstance(
        spool_entry,
        dict
    ):

        raise ValueError(
            "The schema-v2 spool entry "
            "must be a dictionary."
        )

    spool_entry["spool_id"] = (
        spool_id
    )

    profiles = spool_entry.setdefault(
        "profiles",
        []
    )

    if not isinstance(
        profiles,
        list
    ):

        raise ValueError(
            "The schema-v2 profiles section "
            "must be a list."
        )

    existing_position = find_profile_index(
        profiles,
        preset_path.name
    )

    existing_primary = False

    if existing_position is not None:

        existing_profile = profiles[
            existing_position
        ]

        if isinstance(
            existing_profile,
            dict
        ):

            existing_primary = bool(
                existing_profile.get(
                    "primary",
                    False
                )
            )

    new_profile = (
        build_schema_v2_profile_entry(
            spool,
            preset_path,
            preset_name,
            primary=existing_primary
        )
    )

    if existing_position is None:

        profiles.append(
            new_profile
        )

    else:

        profiles[
            existing_position
        ] = new_profile

    if len(profiles) == 1:

        profiles[0]["primary"] = True

    index_data["schema_version"] = (
        IMPORT_INDEX_SCHEMA_VERSION
    )

    index_data["updated_at"] = (
        datetime.now().isoformat(
            timespec="seconds"
        )
    )

    return True


def convert_import_index_to_schema_v2(index_data):
    """Return a schema-v2 copy of an empty, v1, or v2 import index."""
    if not isinstance(index_data, dict):
        index_data = {}
    if import_index_schema_version(index_data) >= 2:
        converted = dict(index_data)
        converted.setdefault("spools", {})
        return converted

    converted_spools = {}
    for spool_id, legacy_entry in index_data.items():
        expected_id = str(spool_id).strip()
        if not expected_id.isdigit() or not isinstance(legacy_entry, dict):
            continue
        normalized = normalize_index_profile_entry(legacy_entry)
        if normalized is None:
            continue
        normalized["primary"] = True
        converted_spools[expected_id] = {
            "spool_id": expected_id,
            "profiles": [normalized]
        }

    return {
        "schema_version": IMPORT_INDEX_SCHEMA_VERSION,
        "updated_at": datetime.now().isoformat(timespec="seconds"),
        "spools": converted_spools
    }


def upgrade_import_index_to_schema_v2(save=True, create_backup=True):
    """Safely upgrade the active index; a fresh index starts directly at v2."""
    current = load_import_index()
    if import_index_schema_version(current) >= 2:
        return {
            "success": True,
            "upgraded": False,
            "index_data": current,
            "backup_path": None,
            "message": "The import index already uses schema v2."
        }

    backup_path = None
    if create_backup and IMPORT_INDEX_FILE.exists():
        backup = backup_import_index()
        if not backup.get("success", False):
            return {
                "success": False,
                "upgraded": False,
                "index_data": current,
                "backup_path": None,
                "message": (
                    "The legacy import index could not be backed up before "
                    "schema migration. " + str(backup.get("message", ""))
                )
            }
        backup_path = backup.get("backup_path")

    converted = convert_import_index_to_schema_v2(current)
    if save:
        try:
            save_import_index(converted)
        except Exception as exc:
            return {
                "success": False,
                "upgraded": False,
                "index_data": current,
                "backup_path": backup_path,
                "message": "The import index could not be upgraded. " + sanitized_log_text(exc)
            }
    return {
        "success": True,
        "upgraded": True,
        "index_data": converted,
        "backup_path": backup_path,
        "message": "The import index was upgraded to schema v2."
    }


def record_import_in_index(
    spool,
    preset_path,
    preset_name
):

    spool_id = str(
        spool.get(
            "id",
            ""
        )
    ).strip()

    if not spool_id:

        return False

    migration = upgrade_import_index_to_schema_v2(
        save=False,
        create_backup=False
    )
    if not migration.get("success", False):
        return False
    index_data = migration.get("index_data", {})

    recorded = record_import_in_schema_v2_index(
        index_data,
        spool,
        preset_path,
        preset_name
    )
    if not recorded:
        return False

    save_import_index(index_data)

    return True


def indexed_preset_path(
    index_entry
):

    if not isinstance(
        index_entry,
        dict
    ):

        return None

    preset_file = str(
        index_entry.get(
            "preset_file",
            ""
        )
    ).strip()

    if not preset_file:

        return None

    filament_dir = (
        active_orca_filament_directory()
    )

    if filament_dir is None:

        return None

    return (
        filament_dir /
        preset_file
    )


def validate_index_profile_entry(
    spool_id,
    profile_entry,
    index_data=None
):

    expected_id = str(
        spool_id
    ).strip()

    result = {
        "status":
            "invalid",

        "preset_path":
            None,

        "profile":
            profile_entry,

        "message":
            "The import index profile entry is invalid."
    }

    if not expected_id:

        return result

    if not isinstance(
        profile_entry,
        dict
    ):

        return result

    if index_data is None:

        index_data = (
            load_import_index()
        )

    preset_path = (
        indexed_preset_path(
            profile_entry
        )
    )

    result["preset_path"] = (
        preset_path
    )

    if preset_path is None:

        result["message"] = (
            "The indexed preset path could not "
            "be resolved."
        )

        return result

    if preset_path.exists():

        detected_id = (
            preset_managed_spool_id(
                preset_path
            )
        )

        if detected_id is None:

            return {
                "status":
                    "unmanaged",

                "preset_path":
                    preset_path,

                "profile":
                    profile_entry,

                "message":
                    (
                        "The indexed preset exists but "
                        "does not contain SpoolMan "
                        "management markers."
                    )
            }

        if detected_id != expected_id:

            return {
                "status":
                    "id_mismatch",

                "preset_path":
                    preset_path,

                "profile":
                    profile_entry,

                "detected_spool_id":
                    detected_id,

                "message":
                    (
                        "The indexed preset exists, but "
                        "its embedded SpoolMan ID does "
                        "not match."
                    )
            }

        return {
            "status":
                "current",

            "preset_path":
                preset_path,

            "profile":
                profile_entry,

            "message":
                "The indexed managed preset exists."
        }

    indexed_profiles = (
        import_index_profiles_for_spool(
            index_data,
            expected_id
        )
    )

    indexed_file_names = set()

    missing_index_profiles = []

    for indexed_profile in indexed_profiles:

        if not isinstance(
            indexed_profile,
            dict
        ):

            continue

        indexed_file_name = str(
            indexed_profile.get(
                "preset_file",
                ""
            )
            or ""
        ).strip().lower()

        if indexed_file_name:

            indexed_file_names.add(
                indexed_file_name
            )

        indexed_path = (
            indexed_preset_path(
                indexed_profile
            )
        )

        if (
            indexed_path is not None
            and
            not indexed_path.exists()
        ):

            missing_index_profiles.append(
                indexed_profile
            )

    managed_paths = (
        find_all_managed_presets_for_spool(
            expected_id
        )
    )

    unmatched_managed_paths = [
        managed_path
        for managed_path in managed_paths
        if managed_path.name.lower()
        not in indexed_file_names
    ]

    if not unmatched_managed_paths:

        return {
            "status":
                "missing",

            "preset_path":
                preset_path,

            "profile":
                profile_entry,

            "message":
                (
                    "The indexed preset file could not "
                    "be found. All remaining managed "
                    "preset files are accounted for by "
                    "other index profiles."
                )
        }

    if (
        len(missing_index_profiles) == 1
        and
        len(unmatched_managed_paths) == 1
    ):

        return {
            "status":
                "moved_or_renamed",

            "preset_path":
                unmatched_managed_paths[0],

            "profile":
                profile_entry,

            "matching_paths":
                unmatched_managed_paths,

            "message":
                (
                    "The indexed file is missing, but "
                    "one unindexed managed preset with "
                    "the same SpoolMan ID was found."
                )
        }

    return {
        "status":
            "ambiguous",

        "preset_path":
            None,

        "profile":
            profile_entry,

        "matching_paths":
            unmatched_managed_paths,

        "message":
            (
                "The indexed file is missing, but "
                "unindexed managed presets with the "
                "same SpoolMan ID were found. The "
                "correct replacement cannot be "
                "determined safely."
            )
    }


def validate_index_profiles_for_spool(
    index_data,
    spool_id
):

    profiles = (
        import_index_profiles_for_spool(
            index_data,
            spool_id
        )
    )

    validation_results = []

    for profile in profiles:

        validation_results.append(
            validate_index_profile_entry(
                spool_id,
                profile,
                index_data=index_data
            )
        )

    return validation_results


def summarize_index_profiles_for_spool(
    index_data,
    spool_id
):

    profiles = (
        import_index_profiles_for_spool(
            index_data,
            spool_id
        )
    )

    validation_results = (
        validate_index_profiles_for_spool(
            index_data,
            spool_id
        )
    )

    status_counts = {}

    for validation in validation_results:

        status = str(
            validation.get(
                "status",
                "invalid"
            )
        )

        status_counts[status] = (
            status_counts.get(
                status,
                0
            )
            +
            1
        )

    primary_profile = (
        primary_index_profile_for_spool(
            index_data,
            spool_id
        )
    )

    return {
        "spool_id":
            str(
                spool_id
            ),

        "profile_count":
            len(
                profiles
            ),

        "profiles":
            profiles,

        "validations":
            validation_results,

        "status_counts":
            status_counts,

        "primary_profile":
            primary_profile,

        "has_unique_primary":
            primary_profile is not None
    }


def indexed_profile_for_preset_path(
    index_data,
    spool_id,
    preset_path
):

    if preset_path is None:

        return None

    expected_file = (
        preset_path.name.lower()
    )

    profiles = (
        import_index_profiles_for_spool(
            index_data,
            spool_id
        )
    )

    for profile in profiles:

        profile_file = str(
            profile.get(
                "preset_file",
                ""
            )
        ).strip().lower()

        if profile_file == expected_file:

            return profile

    return None


def spool_has_index_profiles(
    index_data,
    spool_id
):

    return bool(
        import_index_profiles_for_spool(
            index_data,
            spool_id
        )
    )


def validate_import_index_entry(
    spool_id,
    index_entry
):

    expected_id = str(
        spool_id
    ).strip()

    result = {
        "status":
            "invalid",

        "preset_path":
            None,

        "message":
            "The import index entry is invalid."
    }

    if not expected_id:

        return result

    indexed_path = indexed_preset_path(
        index_entry
    )

    if (
        indexed_path is not None
        and indexed_path.exists()
    ):

        detected_id = (
            preset_managed_spool_id(
                indexed_path
            )
        )

        if detected_id == expected_id:

            return {
                "status":
                    "current",

                "preset_path":
                    indexed_path,

                "message":
                    "The indexed managed preset exists."
            }

        return {
            "status":
                "id_mismatch",

            "preset_path":
                indexed_path,

            "message":
                (
                    "The indexed preset exists, but its "
                    "embedded SpoolMan ID does not match."
                )
        }

    managed_path = (
        find_managed_preset_for_spool(
            expected_id
        )
    )

    if managed_path is not None:

        return {
            "status":
                "moved_or_renamed",

            "preset_path":
                managed_path,

            "message":
                (
                    "The indexed file is missing, but another "
                    "managed preset with the same SpoolMan ID "
                    "was found."
                )
        }

    return {
        "status":
            "missing",

        "preset_path":
            indexed_path,

        "message":
            "The indexed preset file could not be found."
    }


def validate_import_index():

    index_data = load_import_index()

    validation_results = {}

    schema_version = (
        import_index_schema_version(
            index_data
        )
    )

    if schema_version >= 2:

        spools_data = index_data.get(
            "spools",
            {}
        )

        if not isinstance(
            spools_data,
            dict
        ):

            return validation_results

        spool_ids = spools_data.keys()

    else:

        spool_ids = index_data.keys()

    for spool_id in spool_ids:

        validation_results[
            str(
                spool_id
            )
        ] = summarize_index_profiles_for_spool(
            index_data,
            spool_id
        )

    return validation_results


def sanitized_log_text(
    value,
    maximum_length=2000
):

    text = str(
        value
        or ""
    )

    text = text.replace(
        "\r",
        " "
    )

    text = text.replace(
        "\n",
        " "
    )

    settings = {}

    try:

        settings = (
            load_settings()
        )

    except Exception:

        settings = {}

    configured_url = str(
        settings.get(
            "spoolman_url",
            ""
        )
        or ""
    ).strip()

    if configured_url:

        safe_url = (
            diagnostic_spoolman_url(
                configured_url
            )
        )

        text = text.replace(
            configured_url,
            safe_url
        )

    if len(text) > maximum_length:

        text = (
            text[
                :maximum_length
            ]
            +
            "... [truncated]"
        )

    return text


def rotate_plugin_error_log_if_needed(
    incoming_record_size=0
):

    result = {
        "success":
            True,

        "rotated":
            False,

        "message":
            (
                "Error-log rotation was "
                "not required."
            )
    }

    try:

        incoming_size = int(
            incoming_record_size
            or 0
        )

    except Exception:

        incoming_size = 0

    if incoming_size < 0:

        incoming_size = 0

    try:

        if not PLUGIN_ERROR_LOG_FILE.exists():

            return result

        if not PLUGIN_ERROR_LOG_FILE.is_file():

            return {
                "success":
                    False,

                "rotated":
                    False,

                "message":
                    (
                        "The active diagnostic "
                        "error-log path is not a file."
                    )
            }

        current_size = int(
            PLUGIN_ERROR_LOG_FILE.stat().st_size
        )

        projected_size = (
            current_size
            +
            incoming_size
        )

        if projected_size <= (
            PLUGIN_ERROR_LOG_MAX_BYTES
        ):

            return result

        expected_active_path = (
            PERSISTENT_DIR /
            "spoolman_plugin_errors.log"
        ).resolve()

        expected_previous_path = (
            PERSISTENT_DIR /
            (
                "spoolman_plugin_errors."
                "previous.log"
            )
        ).resolve()

        active_path = (
            PLUGIN_ERROR_LOG_FILE.resolve()
        )

        previous_path = (
            PLUGIN_PREVIOUS_ERROR_LOG_FILE.resolve()
        )

        if active_path != expected_active_path:

            return {
                "success":
                    False,

                "rotated":
                    False,

                "message":
                    (
                        "The active diagnostic "
                        "error-log path is unexpected."
                    )
            }

        if previous_path != expected_previous_path:

            return {
                "success":
                    False,

                "rotated":
                    False,

                "message":
                    (
                        "The previous diagnostic "
                        "error-log path is unexpected."
                    )
            }

        if (
            PLUGIN_PREVIOUS_ERROR_LOG_FILE.exists()
            and
            not PLUGIN_PREVIOUS_ERROR_LOG_FILE.is_file()
        ):

            return {
                "success":
                    False,

                "rotated":
                    False,

                "message":
                    (
                        "The previous diagnostic "
                        "error-log path exists but "
                        "is not a file."
                    )
            }

        if PLUGIN_PREVIOUS_ERROR_LOG_FILE.exists():

            PLUGIN_PREVIOUS_ERROR_LOG_FILE.unlink()

        PLUGIN_ERROR_LOG_FILE.replace(
            PLUGIN_PREVIOUS_ERROR_LOG_FILE
        )

        return {
            "success":
                True,

            "rotated":
                True,

            "message":
                (
                    "The diagnostic error log was "
                    "rotated before appending the "
                    "new exception."
                )
        }

    except Exception as exc:

        return {
            "success":
                False,

            "rotated":
                False,

            "message":
                (
                    "The diagnostic error log could "
                    "not be rotated.\n\n"
                    +
                    str(
                        exc
                    )
                )
        }


def log_plugin_exception(
    operation,
    exception,
    context=None
):

    try:

        operation_text = (
            sanitized_log_text(
                operation,
                maximum_length=200
            )
        )

        exception_type = (
            type(
                exception
            ).__name__
        )

        exception_message = (
            sanitized_log_text(
                exception,
                maximum_length=2000
            )
        )

        if context is None:

            context = {}

        if not isinstance(
            context,
            dict
        ):

            context = {
                "context":
                    context
            }

        sanitized_context = {}

        blocked_context_keys = {
            "password",
            "token",
            "authorization",
            "cookie",
            "settings",
            "preset_contents",
            "response_body",
            "index_contents"
        }

        for key, value in context.items():

            key_text = str(
                key
            ).strip()

            if not key_text:

                continue

            if key_text.lower() in (
                blocked_context_keys
            ):

                sanitized_context[
                    key_text
                ] = "[redacted]"

                continue

            sanitized_context[
                key_text
            ] = sanitized_log_text(
                value,
                maximum_length=500
            )

        traceback_text = (
            "".join(
                traceback.format_exception(
                    type(
                        exception
                    ),
                    exception,
                    exception.__traceback__
                )
            )
        ).strip()

        if not traceback_text:

            traceback_text = (
                exception_type
                +
                ": "
                +
                exception_message
            )

        timestamp = (
            datetime.now().isoformat(
                timespec="seconds"
            )
        )

        record_lines = [
            (
                "==== SpoolMan Importer Error ===="
            ),
            (
                "Timestamp: "
                +
                timestamp
            ),
            (
                "Plugin version: "
                +
                PLUGIN_VERSION
            ),
            (
                "Operation: "
                +
                operation_text
            ),
            (
                "Exception type: "
                +
                exception_type
            ),
            (
                "Message: "
                +
                exception_message
            )
        ]

        if sanitized_context:

            record_lines.append(
                "Context:"
            )

            for key in sorted(
                sanitized_context.keys()
            ):

                record_lines.append(
                    "  "
                    +
                    key
                    +
                    ": "
                    +
                    sanitized_context[
                        key
                    ]
                )

        record_lines.extend([
            "Traceback:",
            traceback_text,
            (
                "==== End SpoolMan Importer Error ===="
            ),
            ""
        ])

        record_text = (
            "\n".join(
                record_lines
            )
        )

        record_bytes = len(
            record_text.encode(
                "utf-8"
            )
        )

        rotation_result = (
            rotate_plugin_error_log_if_needed(
                incoming_record_size=record_bytes
            )
        )

        with PLUGIN_ERROR_LOG_FILE.open(
            "a",
            encoding="utf-8"
        ) as log_file:

            log_file.write(
                record_text
            )

        return {
            "success":
                True,

            "log_path":
                PLUGIN_ERROR_LOG_FILE,

            "rotation_success":
                rotation_result.get(
                    "success",
                    False
                ),

            "rotated":
                rotation_result.get(
                    "rotated",
                    False
                ),

            "rotation_message":
                rotation_result.get(
                    "message",
                    ""
                )
        }

    except Exception:

        return {
            "success":
                False,

            "log_path":
                PLUGIN_ERROR_LOG_FILE
        }


def exception_log_message_suffix(
    log_result
):

    if not isinstance(
        log_result,
        dict
    ):

        return ""

    if not log_result.get(
        "success",
        False
    ):

        return (
            "\n\nThe diagnostic error log "
            "could not be written."
        )

    return (
        "\n\nDiagnostic details were written to:\n"
        +
        str(
            log_result.get(
                "log_path",
                PLUGIN_ERROR_LOG_FILE
            )
        )
    )


def plugin_error_log_information():

    result = {
        "log_path":
            PLUGIN_ERROR_LOG_FILE,

        "exists":
            False,

        "is_file":
            False,

        "size":
            0,

        "modified_at":
            "",

        "previous_log_path":
            PLUGIN_PREVIOUS_ERROR_LOG_FILE,

        "previous_exists":
            False,

        "previous_is_file":
            False,

        "previous_size":
            0,

        "previous_modified_at":
            "",

        "maximum_size":
            PLUGIN_ERROR_LOG_MAX_BYTES,

        "message":
            "The diagnostic error log does not exist."
    }

    try:

        if PLUGIN_ERROR_LOG_FILE.exists():

            result["exists"] = True

            if PLUGIN_ERROR_LOG_FILE.is_file():

                result["is_file"] = True

                log_stat = (
                    PLUGIN_ERROR_LOG_FILE.stat()
                )

                result["size"] = int(
                    log_stat.st_size
                )

                result["modified_at"] = (
                    datetime.fromtimestamp(
                        log_stat.st_mtime
                    ).isoformat(
                        timespec="seconds"
                    )
                )

                result["message"] = (
                    "The diagnostic error log exists."
                )

            else:

                result["message"] = (
                    "The diagnostic error-log path "
                    "exists, but it is not a file."
                )

        if PLUGIN_PREVIOUS_ERROR_LOG_FILE.exists():

            result["previous_exists"] = True

            if PLUGIN_PREVIOUS_ERROR_LOG_FILE.is_file():

                result["previous_is_file"] = True

                previous_stat = (
                    PLUGIN_PREVIOUS_ERROR_LOG_FILE.stat()
                )

                result["previous_size"] = int(
                    previous_stat.st_size
                )

                result["previous_modified_at"] = (
                    datetime.fromtimestamp(
                        previous_stat.st_mtime
                    ).isoformat(
                        timespec="seconds"
                    )
                )

        return result

    except Exception as exc:

        result["message"] = (
            "The diagnostic error-log information "
            "could not be read.\n\n"
            +
            str(
                exc
            )
        )

        return result


def clear_plugin_error_log():

    try:

        expected_paths = {
            (
                PERSISTENT_DIR /
                "spoolman_plugin_errors.log"
            ).resolve(),
            (
                PERSISTENT_DIR /
                (
                    "spoolman_plugin_errors."
                    "previous.log"
                )
            ).resolve()
        }

        configured_paths = {
            PLUGIN_ERROR_LOG_FILE.resolve(),
            PLUGIN_PREVIOUS_ERROR_LOG_FILE.resolve()
        }

    except Exception as exc:

        return {
            "success":
                False,

            "status":
                "path_resolution_failed",

            "removed_count":
                0,

            "message":
                (
                    "The diagnostic error-log paths "
                    "could not be verified.\n\n"
                    +
                    str(
                        exc
                    )
                )
        }

    if configured_paths != expected_paths:

        return {
            "success":
                False,

            "status":
                "unexpected_log_path",

            "removed_count":
                0,

            "message":
                (
                    "The diagnostic error-log paths "
                    "do not match the expected plugin "
                    "log locations."
                )
        }

    existing_paths = []

    for log_path in (
        PLUGIN_ERROR_LOG_FILE,
        PLUGIN_PREVIOUS_ERROR_LOG_FILE
    ):

        if not log_path.exists():

            continue

        if not log_path.is_file():

            return {
                "success":
                    False,

                "status":
                    "log_path_not_file",

                "removed_count":
                    0,

                "message":
                    (
                        "A diagnostic error-log path "
                        "exists, but it is not a file."
                    )
            }

        existing_paths.append(
            log_path
        )

    if not existing_paths:

        return {
            "success":
                True,

            "status":
                "already_clear",

            "removed_count":
                0,

            "message":
                (
                    "The diagnostic error logs are "
                    "already clear."
                )
        }

    removed_paths = []

    try:

        for log_path in existing_paths:

            log_path.unlink()

            removed_paths.append(
                log_path
            )

    except Exception as exc:

        log_result = (
            log_plugin_exception(
                "clear_plugin_error_log",
                exc,
                context={
                    "removed_count":
                        len(
                            removed_paths
                        )
                }
            )
        )

        return {
            "success":
                False,

            "status":
                "delete_failed",

            "removed_count":
                len(
                    removed_paths
                ),

            "message":
                (
                    "The diagnostic error logs could "
                    "not be cleared completely.\n\n"
                    +
                    str(
                        exc
                    )
                    +
                    exception_log_message_suffix(
                        log_result
                    )
                )
        }

    remaining_paths = [
        log_path
        for log_path in (
            PLUGIN_ERROR_LOG_FILE,
            PLUGIN_PREVIOUS_ERROR_LOG_FILE
        )
        if log_path.exists()
    ]

    if remaining_paths:

        return {
            "success":
                False,

            "status":
                "post_delete_verification_failed",

            "removed_count":
                len(
                    removed_paths
                ),

            "message":
                (
                    "One or more diagnostic error "
                    "logs still exist after the clear "
                    "operation."
                )
        }

    return {
        "success":
            True,

        "status":
            "cleared",

        "removed_count":
            len(
                removed_paths
            ),

        "message":
            (
                "The diagnostic error logs were "
                "cleared successfully."
            )
    }


def diagnostic_spoolman_url(
    spoolman_url
):

    clean_url = str(
        spoolman_url
        or ""
    ).strip()

    if not clean_url:

        return "Not configured"

    try:

        parsed_url = (
            urllib.parse.urlsplit(
                clean_url
            )
        )

        if not parsed_url.scheme:

            return "Configured, but invalid"

        if not parsed_url.hostname:

            return "Configured, but invalid"

        host_text = (
            parsed_url.hostname
        )

        if parsed_url.port is not None:

            host_text += (
                ":"
                +
                str(
                    parsed_url.port
                )
            )

        return (
            parsed_url.scheme
            +
            "://"
            +
            host_text
        )

    except Exception:

        return "Configured, but unreadable"


def semantic_version_key(value):
    text = str(value or "").strip()
    if text.lower().startswith("v"):
        text = text[1:]
    core, separator, prerelease = text.partition("-")
    parts = core.split(".")
    if not parts or any(not part.isdigit() for part in parts):
        return None
    numbers = tuple(int(part) for part in (parts + ["0", "0", "0"])[:3])
    if not separator:
        return numbers + (1, (999999,))
    identifiers = []
    for item in prerelease.split("."):
        identifiers.append((0, int(item)) if item.isdigit() else (1, item.lower()))
    return numbers + (0, tuple(identifiers))


def select_github_release(releases, channel):
    channel = normalize_update_channel(channel)
    candidates = []
    for release in releases if isinstance(releases, list) else []:
        if not isinstance(release, dict) or release.get("draft") is True:
            continue
        if channel == "stable" and release.get("prerelease") is True:
            continue
        key = semantic_version_key(release.get("tag_name", ""))
        if key is not None:
            candidates.append((key, release))
    return max(candidates, key=lambda item: item[0])[1] if candidates else None


def github_release_asset_url(release):
    assets = release.get("assets", []) if isinstance(release, dict) else []
    if not isinstance(assets, list):
        return ""
    names = ("spoolman_plugin_any.py", "spoolman_plugin_win_x86_64.py", "spoolman_plugin.py")
    by_name = {str(a.get("name", "")): str(a.get("browser_download_url", "") or "")
               for a in assets if isinstance(a, dict)}
    for name in names:
        if by_name.get(name):
            return by_name[name]
    for name, url in by_name.items():
        if name.startswith("spoolman_plugin_v") and name.endswith(".py") and url:
            return url
    return ""


def check_for_plugin_updates(channel=None):
    settings = load_settings()
    channel = normalize_update_channel(channel or settings.get("update_channel"))
    checked_at = datetime.now().isoformat(timespec="seconds")
    result = {"success": False, "status": "disabled", "channel": channel,
              "installed_version": PLUGIN_VERSION, "available_version": "",
              "checked_at": checked_at, "release_url": "", "asset_url": "",
              "published_at": "", "release_notes": "", "message": "Update checking is disabled."}
    if channel == "disabled":
        return result
    connection = None
    try:
        # OrcaSlicer's restricted plugin runtime may not discover this codec
        # lazily when HTTPS first resolves a hostname. Import it above and
        # verify registration before opening the GitHub connection.
        codecs.lookup("idna")
        connection = http.client.HTTPSConnection("api.github.com", 443, timeout=UPDATE_CHECK_TIMEOUT_SECONDS)
        connection.request("GET", GITHUB_RELEASES_API, headers={
            "Accept": "application/vnd.github+json",
            "User-Agent": "SpoolMan-Importer/" + PLUGIN_VERSION,
            "X-GitHub-Api-Version": "2022-11-28"
        })
        response = connection.getresponse()
        body = response.read().decode("utf-8", errors="replace")
        if response.status < 200 or response.status >= 300:
            raise RuntimeError("GitHub returned HTTP " + str(response.status) + ".")
        releases = json.loads(body)
        if not isinstance(releases, list):
            raise RuntimeError("GitHub returned an unexpected release response.")
        release = select_github_release(releases, channel)
        if release is None:
            result.update(success=True, status="no_releases", message="No eligible published releases were found for this channel.")
        else:
            available = str(release.get("tag_name", "") or "").lstrip("vV")
            installed_key = semantic_version_key(PLUGIN_VERSION)
            available_key = semantic_version_key(available)
            if available_key > installed_key:
                status, message = "update_available", "A newer plugin version is available."
            elif available_key == installed_key:
                status, message = "up_to_date", "The installed plugin is up to date."
            else:
                status, message = "installed_newer", "The installed build is newer than the selected channel release."
            notes = str(release.get("body", "") or "").strip()
            result.update(success=True, status=status, available_version=available,
                          release_url=str(release.get("html_url", "") or ""),
                          asset_url=github_release_asset_url(release),
                          published_at=str(release.get("published_at", "") or ""),
                          release_notes=notes[:2000], message=message,
                          prerelease=bool(release.get("prerelease", False)))
    except LookupError as exc:
        result.update(
            status="check_failed",
            message=(
                "The update check could not initialize the required "
                "hostname encoding: " + sanitized_log_text(exc, 500)
            )
        )
    except Exception as exc:
        result.update(status="check_failed", message="The update check could not be completed: " + sanitized_log_text(exc, 500))
    finally:
        if connection is not None:
            try: connection.close()
            except Exception: pass
    settings["last_update_check_at"] = checked_at
    settings["last_update_check_status"] = result["status"]
    settings["last_update_check_version"] = result.get("available_version", "")
    try: save_settings(settings)
    except Exception: pass
    return result


def create_spoolman_connection(
    parsed_url,
    timeout=10
):

    if not isinstance(
        parsed_url,
        urllib.parse.SplitResult
    ):

        raise ValueError(
            "The parsed SpoolMan URL is invalid."
        )

    scheme = str(
        parsed_url.scheme
        or ""
    ).strip().lower()

    hostname = str(
        parsed_url.hostname
        or ""
    ).strip()

    if not hostname:

        raise ValueError(
            "The SpoolMan URL does not contain "
            "a valid hostname."
        )

    try:

        timeout_value = float(
            timeout
        )

    except Exception:

        timeout_value = 10.0

    if timeout_value <= 0:

        timeout_value = 10.0

    if scheme == "http":

        return http.client.HTTPConnection(
            hostname,
            parsed_url.port or 80,
            timeout=timeout_value
        )

    if scheme == "https":

        return http.client.HTTPSConnection(
            hostname,
            parsed_url.port or 443,
            timeout=timeout_value
        )

    raise ValueError(
        (
            "The SpoolMan URL must use "
            "http:// or https://."
        )
    )


def spoolman_api_request_path(
    parsed_url,
    api_path
):

    base_path = str(
        parsed_url.path
        or ""
    ).strip()

    requested_path = str(
        api_path
        or ""
    ).strip()

    if not requested_path:

        requested_path = "/"

    if not requested_path.startswith(
        "/"
    ):

        requested_path = (
            "/"
            +
            requested_path
        )

    if not base_path:

        return requested_path

    normalized_base_path = (
        "/"
        +
        base_path.strip(
            "/"
        )
    )

    return (
        normalized_base_path
        +
        requested_path
    )


def classify_spoolman_connection_error(exception=None, http_status=None, status=None):
    text = str(exception or "").strip().lower()
    status_text = str(status or "").strip().lower()
    try:
        code = int(http_status) if http_status is not None else None
    except Exception:
        code = None
    result = {
        "category": "unknown",
        "label": "Connection error",
        "guidance": "Verify the SpoolMan URL, server availability, and local network access."
    }
    if isinstance(exception, ssl.SSLCertVerificationError) or "certificate verify failed" in text:
        result.update(category="tls_certificate", label="TLS certificate validation failed", guidance="Use a certificate trusted by this computer, or correct the server certificate chain.")
    elif isinstance(exception, socket.gaierror) or "getaddrinfo failed" in text or "name or service not known" in text:
        result.update(category="hostname", label="Hostname could not be resolved", guidance="Check the hostname, DNS configuration, or use the correct local IP address.")
    elif isinstance(exception, ConnectionRefusedError) or "connection refused" in text or "actively refused" in text:
        result.update(category="refused", label="Connection refused", guidance="Confirm SpoolMan is running and that the configured host and port are correct.")
    elif isinstance(exception, (TimeoutError, socket.timeout)) or "timed out" in text or "timeout" in text:
        result.update(category="timeout", label="Connection timed out", guidance="Confirm the server is reachable and that a firewall or proxy is not delaying the request.")
    elif code in {401, 403} or "http status 401" in text or "http status 403" in text:
        result.update(category="authentication", label="Server access was denied", guidance="The server or reverse proxy requires access that the plugin does not currently provide.")
    elif code == 404 or "http status 404" in text:
        result.update(category="endpoint_not_found", label="SpoolMan API endpoint was not found", guidance="Check the server URL and reverse-proxy base path. Do not include the API endpoint itself.")
    elif code is not None and code >= 500:
        result.update(category="server_error", label="SpoolMan server error", guidance="The server was reached but could not complete the request. Check the SpoolMan server logs.")
    elif status_text == "invalid_json" or "not valid json" in text:
        result.update(category="invalid_json", label="Server returned invalid JSON", guidance="The URL may point to a web page or proxy fallback instead of the SpoolMan API.")
    elif status_text == "unexpected_response" or "unexpected json structure" in text or "did not return a list" in text:
        result.update(category="incompatible_response", label="Unexpected SpoolMan API response", guidance="The spool endpoint format was not compatible with this plugin version.")
    elif status_text in {"invalid_url", "unsupported_scheme", "invalid_hostname"} or "url must" in text or "valid hostname" in text:
        result.update(category="invalid_url", label="Invalid SpoolMan URL", guidance="Enter a complete URL beginning with http:// or https:// and include the port when required.")
    elif code is not None:
        result.update(category="http_error", label="SpoolMan HTTP error", guidance="The server rejected the request. Review the HTTP status and configured base path.")
    return result


def test_spoolman_connection(
    requested_url=None
):

    if requested_url is None:

        settings = (
            load_settings()
        )

        supplied_url = str(
            settings.get(
                "spoolman_url",
                ""
            )
            or ""
        ).strip()

        url_source = (
            "saved_settings"
        )

    else:

        supplied_url = str(
            requested_url
            or ""
        ).strip()

        url_source = (
            "settings_field"
        )

    url_validation = (
        validate_spoolman_url(
            supplied_url
        )
    )

    configured_url = str(
        url_validation.get(
            "normalized_url",
            ""
        )
        or ""
    ).strip()

    safe_url = (
        diagnostic_spoolman_url(
            configured_url
        )
    )

    result = {
        "success":
            False,

        "url_source":
            url_source,

        "status":
            "not_tested",

        "server":
            safe_url,

        "http_status":
            None,

        "response_reason":
            "",

        "spool_count":
            0,

        "elapsed_ms":
            0,

        "message":
            (
                "The SpoolMan connection test "
                "was not completed."
            )
    }

    if not url_validation.get(
        "valid",
        False
    ):

        result["status"] = (
            "invalid_url"
        )

        result["message"] = (
            url_validation.get(
                "message",
                (
                    "The SpoolMan URL "
                    "is invalid."
                )
            )
        )

        return result

    try:

        parsed_url = (
            urllib.parse.urlsplit(
                configured_url
            )
        )

    except Exception:

        result["status"] = (
            "invalid_url"
        )

        result["message"] = (
            "The normalized SpoolMan URL "
            "could not be parsed."
        )

        return result

    connection = None

    start_time = (
        time.monotonic()
    )

    try:

        connection = (
            create_spoolman_connection(
                parsed_url,
                timeout=10
            )
        )

        request_path = (
            spoolman_api_request_path(
                parsed_url,
                "/api/v1/spool"
            )
        )

        connection.request(
            "GET",
            request_path,
            headers={
                "Accept":
                    "application/json"
            }
        )

        response = (
            connection.getresponse()
        )

        response_content_type = str(
            response.getheader(
                "Content-Type",
                ""
            )
            or ""
        ).strip()

        response_body = (
            response.read()
        )

        elapsed_ms = int(
            round(
                (
                    time.monotonic()
                    -
                    start_time
                )
                *
                1000
            )
        )

        result["elapsed_ms"] = (
            elapsed_ms
        )

        result["http_status"] = int(
            response.status
        )

        result["response_reason"] = str(
            response.reason
            or ""
        )

        if (
            response.status < 200
            or
            response.status >= 300
        ):

            result["status"] = (
                "http_error"
            )

            result["message"] = (
                "The SpoolMan server responded "
                "with HTTP status "
                +
                str(
                    response.status
                )
                +
                (
                    " "
                    +
                    str(
                        response.reason
                    )
                    if response.reason
                    else ""
                )
                +
                "."
            )

            return result

        try:

            decoded_body = (
                response_body.decode(
                    "utf-8",
                    errors="strict"
                )
            )

            response_data = (
                json.loads(
                    decoded_body
                )
            )

        except Exception:

            result["status"] = (
                "invalid_json"
            )

            result["message"] = (
                "The SpoolMan server responded "
                "successfully, but the response "
                "was not valid JSON. Response "
                "Content-Type: "
                +
                (
                    response_content_type
                    if response_content_type
                    else "not provided"
                )
                +
                "."
            )

            return result

        if not isinstance(
            response_data,
            list
        ):

            result["status"] = (
                "unexpected_response"
            )

            result["message"] = (
                "The SpoolMan server returned "
                "JSON, but the spool endpoint did "
                "not return a list."
            )

            return result

        result["success"] = True

        result["status"] = (
            "connected"
        )

        result["spool_count"] = len(
            response_data
        )

        result["message"] = (
            "The SpoolMan connection test "
            "completed successfully."
        )

        return result

    except Exception as exc:

        elapsed_ms = int(
            round(
                (
                    time.monotonic()
                    -
                    start_time
                )
                *
                1000
            )
        )

        result["elapsed_ms"] = (
            elapsed_ms
        )

        log_result = (
            log_plugin_exception(
                "test_spoolman_connection",
                exc,
                context={
                    "server":
                        safe_url
                }
            )
        )

        result["status"] = (
            "connection_failed"
        )

        result["message"] = (
            "The SpoolMan server could "
            "not be reached.\n\n"
            +
            sanitized_log_text(
                exc
            )
            +
            exception_log_message_suffix(
                log_result
            )
        )

        return result

    finally:

        if connection is not None:

            try:

                connection.close()

            except Exception:

                pass


def format_spoolman_connection_test(
    result
):

    lines = []

    if result.get(
        "success",
        False
    ):

        lines.append(
            "SpoolMan Connection Test Passed"
        )

    else:

        lines.append(
            "SpoolMan Connection Test Failed"
        )

    lines.append(
        ""
    )

    lines.append(
        "Server: "
        +
        str(
            result.get(
                "server",
                "Not configured"
            )
        )
    )

    url_source = str(
        result.get(
            "url_source",
            "saved_settings"
        )
        or "saved_settings"
    )

    if url_source == "settings_field":

        lines.append(
            "URL source: Current Settings field"
        )

    else:

        lines.append(
            "URL source: Saved Settings"
        )

    if not result.get("success", False):
        classification = classify_spoolman_connection_error(
            exception=result.get("message", ""),
            http_status=result.get("http_status"),
            status=result.get("status", "")
        )
        lines.append("Failure category: " + classification.get("label", "Connection error"))
        lines.append("Suggested action: " + classification.get("guidance", ""))

    http_status = result.get(
        "http_status"
    )

    if http_status is not None:

        status_line = (
            "HTTP status: "
            +
            str(
                http_status
            )
        )

        response_reason = str(
            result.get(
                "response_reason",
                ""
            )
            or ""
        ).strip()

        if response_reason:

            status_line += (
                " "
                +
                response_reason
            )

        lines.append(
            status_line
        )

    lines.append(
        "Elapsed time: "
        +
        str(
            result.get(
                "elapsed_ms",
                0
            )
        )
        +
        " ms"
    )

    if result.get(
        "success",
        False
    ):

        lines.append(
            "Spools returned: "
            +
            str(
                result.get(
                    "spool_count",
                    0
                )
            )
        )

    lines.append(
        ""
    )

    lines.append(
        str(
            result.get(
                "message",
                ""
            )
        )
    )

    lines.append(
        ""
    )

    lines.append(
        "This connection test was read-only."
    )

    lines.append(
        (
            "No Settings, import-index, backup, "
            "diagnostic-log, or Orca preset file "
            "was changed by a successful test."
        )
    )

    return "\n".join(
        lines
    )


def spoolman_json_get(api_path):
    settings = load_settings()
    spoolman_url = str(settings.get("spoolman_url", "") or "").strip()
    if not spoolman_url:
        raise ValueError("SpoolMan has not been configured.")
    parsed_url = urllib.parse.urlsplit(spoolman_url)
    connection = create_spoolman_connection(parsed_url, timeout=15)
    try:
        request_path = spoolman_api_request_path(parsed_url, api_path)
        connection.request("GET", request_path, headers={"Accept": "application/json"})
        response = connection.getresponse()
        body = response.read().decode("utf-8", errors="replace")
        if response.status < 200 or response.status >= 300:
            raise RuntimeError(
                "SpoolMan returned HTTP " + str(response.status) +
                (" " + str(response.reason) if response.reason else "")
            )
        return json.loads(body)
    finally:
        connection.close()


def decode_spoolman_extra_value(value):
    value = unwrap_spoolman_extra_value(value)
    if not isinstance(value, str):
        return value
    text = value.strip()
    if not text:
        return ""
    try:
        return json.loads(text)
    except Exception:
        return value


def build_spoolman_field_discovery():
    spools = fetch_spools()
    definitions = {}
    for entity in ("spool", "filament", "vendor"):
        rows = spoolman_json_get("/api/v1/field/" + entity)
        definitions[entity] = rows if isinstance(rows, list) else []

    built_in_fields = {
        "spool": (
            ("id", "ID", "integer", ""),
            ("registered", "Registered", "datetime", ""),
            ("first_used", "First Used", "datetime", ""),
            ("last_used", "Last Used", "datetime", ""),
            ("price", "Price", "float", "currency"),
            ("initial_weight", "Initial Weight", "float", "g"),
            ("spool_weight", "Spool Weight", "float", "g"),
            ("remaining_weight", "Remaining Weight", "float", "g"),
            ("used_weight", "Used Weight", "float", "g"),
            ("remaining_length", "Remaining Length", "float", "mm"),
            ("used_length", "Used Length", "float", "mm"),
            ("location", "Location", "text", ""),
            ("lot_nr", "Lot / Batch Number", "text", ""),
            ("comment", "Comment", "text", ""),
            ("archived", "Archived", "boolean", ""),
            ("tags", "Tags", "array", "")
        ),
        "filament": (
            ("id", "ID", "integer", ""),
            ("registered", "Registered", "datetime", ""),
            ("name", "Name", "text", ""),
            ("material", "Material", "text", ""),
            ("price", "Price", "float", "currency"),
            ("density", "Density", "float", "g/cm3"),
            ("diameter", "Diameter", "float", "mm"),
            ("weight", "Filament Weight", "float", "g"),
            ("spool_weight", "Empty Spool Weight", "float", "g"),
            ("article_number", "Article Number", "text", ""),
            ("comment", "Comment", "text", ""),
            ("settings_extruder_temp", "Extruder Temperature", "integer", "C"),
            ("settings_bed_temp", "Bed Temperature", "integer", "C"),
            ("color_hex", "Color", "text", "hex"),
            ("multi_color_hexes", "Multi-Color Values", "text", "hex"),
            ("multi_color_direction", "Multi-Color Direction", "choice", ""),
            ("external_id", "External ID", "text", ""),
            ("tags", "Tags", "array", "")
        ),
        "vendor": (
            ("id", "ID", "integer", ""),
            ("registered", "Registered", "datetime", ""),
            ("name", "Name", "text", ""),
            ("comment", "Comment", "text", ""),
            ("empty_spool_weight", "Empty Spool Weight", "float", "g"),
            ("external_id", "External ID", "text", "")
        )
    }

    def entity_value(spool, entity):
        if entity == "filament":
            return spool.get("filament", {})
        if entity == "vendor":
            return spool.get("filament", {}).get("vendor", {})
        return spool

    result = []
    mapped_sources = set(load_settings().get("field_mappings", {}).values())
    for entity, fields in built_in_fields.items():
        for key, name, field_type, unit in fields:
            populated = 0
            sample = None
            for spool in spools:
                container = entity_value(spool, entity)
                value = container.get(key) if isinstance(container, dict) else None
                if value not in (None, "", [], {}):
                    populated += 1
                    if sample is None:
                        sample = value
            source = entity + "." + key
            result.append({
                "entity": entity, "key": key, "name": name,
                "field_type": field_type, "unit": unit,
                "populated_count": populated,
                "sample": "" if sample is None else str(sample),
                "source": source, "custom": False,
                "recognized": source in mapped_sources
            })

    for entity in ("spool", "filament", "vendor"):
        for definition in definitions[entity]:
            key = str(definition.get("key", "") or "").strip()
            populated = 0
            sample = None
            for spool in spools:
                target = entity_value(spool, entity)
                extra = target.get("extra", {}) if isinstance(target, dict) else {}
                if not isinstance(extra, dict) or key not in extra:
                    continue
                decoded = decode_spoolman_extra_value(extra.get(key))
                if decoded not in (None, "", [], {}):
                    populated += 1
                    if sample is None:
                        sample = decoded
            source = entity + ".extra." + key
            result.append({
                "entity": entity, "key": key,
                "name": str(definition.get("name", key) or key),
                "field_type": str(definition.get("field_type", "") or ""),
                "unit": str(definition.get("unit", "") or ""),
                "populated_count": populated,
                "sample": "" if sample is None else str(sample),
                "source": source, "custom": True,
                "recognized": source in mapped_sources
            })
    result.sort(key=lambda row: (row["entity"], row["custom"], row["name"].lower(), row["key"]))
    return {
        "generated_at": datetime.now().isoformat(timespec="seconds"),
        "spool_count": len(spools), "fields": result,
        "built_in_count": sum(1 for row in result if not row["custom"]),
        "custom_count": sum(1 for row in result if row["custom"]),
        "date_acquired_found": any(
            row["entity"] == "spool" and row["key"] == "date_acquired" and row["custom"]
            for row in result
        )
    }


def fetch_spools():

    settings = (
        load_settings()
    )

    spoolman_url = str(
        settings.get(
            "spoolman_url",
            ""
        )
        or ""
    ).strip()

    if not spoolman_url:

        raise ValueError(
            "SpoolMan has not been configured. "
            "Open Settings and enter the "
            "SpoolMan server URL."
        )

    try:

        parsed_url = (
            urllib.parse.urlsplit(
                spoolman_url
            )
        )

    except Exception as exc:

        raise ValueError(
            "The SpoolMan URL could not be parsed."
        ) from exc

    scheme = str(
        parsed_url.scheme
        or ""
    ).strip().lower()

    if scheme not in {
        "http",
        "https"
    }:

        raise ValueError(
            "The SpoolMan URL must use "
            "http:// or https://."
        )

    if not parsed_url.hostname:

        raise ValueError(
            "The SpoolMan URL does not contain "
            "a valid hostname."
        )

    connection = None

    try:

        connection = (
            create_spoolman_connection(
                parsed_url,
                timeout=10
            )
        )

        request_path = (
            spoolman_api_request_path(
                parsed_url,
                "/api/v1/spool"
            )
        )

        connection.request(
            "GET",
            request_path,
            headers={
                "Accept":
                    "application/json"
            }
        )

        response = (
            connection.getresponse()
        )

        response_content_type = str(
            response.getheader(
                "Content-Type",
                ""
            )
            or ""
        ).strip()

        response_body = (
            response.read()
        )

        if (
            response.status < 200
            or
            response.status >= 300
        ):

            status_text = (
                str(
                    response.status
                )
            )

            response_reason = str(
                response.reason
                or ""
            ).strip()

            if response_reason:

                status_text += (
                    " "
                    +
                    response_reason
                )

            raise RuntimeError(
                "The SpoolMan server returned "
                "HTTP status "
                +
                status_text
                +
                "."
            )

        try:

            decoded_body = (
                response_body.decode(
                    "utf-8",
                    errors="strict"
                )
            )

        except Exception as exc:

            raise RuntimeError(
                "The SpoolMan response could "
                "not be decoded as UTF-8."
            ) from exc

        try:

            response_data = (
                json.loads(
                    decoded_body
                )
            )

        except Exception as exc:

            content_type_text = (
                response_content_type
                if response_content_type
                else "not provided"
            )

            raise RuntimeError(
                "The SpoolMan server returned "
                "a response that was not valid JSON. "
                "Response Content-Type: "
                +
                content_type_text
                +
                "."
            ) from exc

        if not isinstance(
            response_data,
            list
        ):

            raise RuntimeError(
                "The SpoolMan spool endpoint "
                "returned an unexpected JSON "
                "structure."
            )

        return response_data

    finally:

        if connection is not None:

            try:

                connection.close()

            except Exception:

                pass







def inventory_failure_information(
    operation,
    exception,
    log_result=None
):

    settings = (
        load_settings()
    )

    configured_url = str(
        settings.get(
            "spoolman_url",
            ""
        )
        or ""
    ).strip()

    safe_server = (
        diagnostic_spoolman_url(
            configured_url
        )
    )

    operation_text = str(
        operation
        or "inventory_load"
    ).strip()

    classification = classify_spoolman_connection_error(
        exception=exception
    )

    exception_text = (
        sanitized_log_text(
            exception,
            maximum_length=1000
        )
    )

    log_available = False
    log_path = ""

    if isinstance(
        log_result,
        dict
    ):

        log_available = bool(
            log_result.get(
                "success",
                False
            )
        )

        if log_available:

            log_path = str(
                log_result.get(
                    "log_path",
                    PLUGIN_ERROR_LOG_FILE
                )
            )

    return {
        "operation":
            operation_text,

        "server":
            safe_server,

        "message":
            (
                exception_text
                if exception_text
                else
                (
                    "The SpoolMan inventory "
                    "could not be loaded."
                )
            ),

        "error_category": classification.get("category", "unknown"),
        "error_label": classification.get("label", "Connection error"),
        "error_guidance": classification.get("guidance", ""),

        "log_available":
            log_available,

        "log_path":
            log_path
    }








def format_date(value):

    if value is None:
        return ""

    text = str(value).strip()

    if not text:
        return ""

    try:
        decoded = json.loads(text)

        if isinstance(decoded, str):
            text = decoded.strip()

    except Exception:
        pass

    if not text:
        return ""

    try:
        normalized = text.replace(
            "Z",
            "+00:00"
        )

        parsed = datetime.fromisoformat(
            normalized
        )

        return parsed.strftime(
            "%Y-%m-%d"
        )

    except Exception:

        if len(text) >= 10:
            return text[:10]

        return text


def spool_acquired_date(spool):

    extra = spool.get(
        "extra",
        {}
    )

    settings = load_settings()
    source = settings.get("field_mappings", {}).get(
        "acquired_date", "spool.extra.date_acquired"
    )
    value = mapped_spoolman_value(spool, source)
    if value in (None, ""):
        value = spool.get("registered")
    return format_date(value)








def template_value_text(value):
    """Convert a SpoolMan value into safe, readable template text."""
    value = decode_spoolman_extra_value(value)
    if value in (None, ""):
        return ""
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (list, tuple, set)):
        return ", ".join(
            template_value_text(item)
            for item in value
            if template_value_text(item)
        )
    if isinstance(value, dict):
        return json.dumps(value, ensure_ascii=False, sort_keys=True)
    return str(value).strip()


def template_variable_value(spool, variable_name):
    """Resolve legacy aliases or explicit SpoolMan source paths."""
    name = str(variable_name or "").strip()
    aliases = {
        "name": "filament.name",
        "brand": "vendor.name",
        "material": "filament.material",
        "spool_id": "spool.id",
        "filament_id": "filament.id",
        "vendor_id": "vendor.id",
        "color": "filament.name",
        "color_hex": "filament.color_hex",
        "lot_number": "spool.lot_nr",
        "location": "spool.location",
        "remaining_weight": "spool.remaining_weight",
        "used_weight": "spool.used_weight",
        "remaining_length": "spool.remaining_length",
        "used_length": "spool.used_length",
    }
    if name == "import_date":
        return datetime.now().strftime("%Y-%m-%d")
    if name == "acquired_date":
        return spool_acquired_date(spool)
    if name == "first_used_date":
        return format_date(spool.get("first_used"))
    if name == "last_used_date":
        return format_date(spool.get("last_used"))
    if name == "registered_date":
        return format_date(spool.get("registered"))
    source = aliases.get(name, name)
    if source.startswith(("spool.", "filament.", "vendor.")):
        value = mapped_spoolman_value(spool, source)
        return "" if value is None else value
    return None


_TEMPLATE_VARIABLE_PATTERN = re.compile(
    r"\{\{?\s*([A-Za-z0-9_.-]+)\s*\}?\}"
)


def apply_template(template, spool):
    """Resolve legacy {alias} and explicit {entity.path} variables.

    Double-brace forms are accepted as well, so both {filament.name}
    and {{filament.name}} work. Unknown variables remain visible to make
    template mistakes discoverable instead of silently deleting text.
    """
    def replace_variable(match):
        value = template_variable_value(spool, match.group(1))
        if value is None:
            return match.group(0)
        return template_value_text(value)

    return _TEMPLATE_VARIABLE_PATTERN.sub(
        replace_variable,
        str(template or "")
    )


def clean_preset_name(value, maximum_length=180):
    """Return a Windows-safe Orca preset name."""
    text = str(value or "")
    text = re.sub(r'[<>:"/\\|?*\x00-\x1f]', " ", text)
    text = re.sub(r"\(\s*\)|\[\s*\]|\{\s*\}", " ", text)
    text = re.sub(r"\s*[-–—|]+\s*(?=$)", "", text)
    text = re.sub(r"(?<=^)\s*[-–—|]+\s*", "", text)
    text = re.sub(r"(?:\s*[-–—|]+\s*){2,}", " - ", text)
    text = re.sub(r"\s+", " ", text).strip(" .-_|")
    if not text:
        raise ValueError("The naming template produced an empty preset name.")
    reserved = {"CON", "PRN", "AUX", "NUL"}
    reserved.update("COM" + str(number) for number in range(1, 10))
    reserved.update("LPT" + str(number) for number in range(1, 10))
    if text.upper() in reserved:
        text = "_" + text
    try:
        limit = max(32, min(int(maximum_length), 220))
    except Exception:
        limit = 180
    text = text[:limit].rstrip(" .-_|")
    if not text:
        raise ValueError("The naming template produced an invalid preset name.")
    return text


def build_preset_name(spool, settings):
    return clean_preset_name(
        apply_template(
            settings["naming_template"],
            spool
        )
    )


def build_gcode(spool, settings):

    return apply_template(
        settings["gcode_template"],
        spool
    )


def build_managed_start_gcode(
    spool,
    settings
):

    spool_id = str(
        spool.get(
            "id",
            ""
        )
    )

    user_gcode = build_gcode(
        spool,
        settings
    ).strip()

    lines = [
        MANAGED_PRESET_MARKER,
        (
            f"{SPOOL_ID_MARKER_PREFIX} "
            f"{spool_id}"
        ),
        "; Filament gcode"
    ]

    if user_gcode:

        lines.append(
            user_gcode
        )

    return (
        "\n".join(lines)
        +
        "\n"
    )






def preset_managed_spool_id(
    preset_path
):

    try:

        preset = json.loads(
            preset_path.read_text(
                encoding="utf-8"
            )
        )

    except Exception:

        return None

    start_gcode = preset.get(
        "filament_start_gcode",
        []
    )

    if isinstance(
        start_gcode,
        list
    ):

        start_gcode_text = "\n".join(
            str(value)
            for value in start_gcode
        )

    else:

        start_gcode_text = str(
            start_gcode
        )

    if MANAGED_PRESET_MARKER not in start_gcode_text:

        return None

    for line in start_gcode_text.splitlines():

        clean_line = line.strip()

        if clean_line.startswith(
            SPOOL_ID_MARKER_PREFIX
        ):

            spool_id = clean_line[
                len(
                    SPOOL_ID_MARKER_PREFIX
                ):
            ].strip()

            if spool_id:

                return spool_id

    return None






def find_managed_preset_for_spool(
    spool_id
):

    filament_dir = (
        active_orca_filament_directory()
    )

    if (
        filament_dir is None
        or not filament_dir.exists()
    ):

        return None

    expected_id = str(
        spool_id
    ).strip()

    if not expected_id:

        return None

    try:

        preset_paths = (
            filament_dir.glob(
                "*.json"
            )
        )

        for preset_path in preset_paths:

            managed_spool_id = (
                preset_managed_spool_id(
                    preset_path
                )
            )

            if managed_spool_id == expected_id:

                return preset_path

    except Exception:

        return None

    return None




def find_all_managed_presets_for_spool(
    spool_id
):

    filament_dir = (
        active_orca_filament_directory()
    )

    if (
        filament_dir is None
        or not filament_dir.exists()
    ):

        return []

    expected_id = str(
        spool_id
    ).strip()

    if not expected_id:

        return []

    matching_paths = []

    try:

        for preset_path in filament_dir.glob(
            "*.json"
        ):

            managed_spool_id = (
                preset_managed_spool_id(
                    preset_path
                )
            )

            if managed_spool_id == expected_id:

                matching_paths.append(
                    preset_path
                )

    except Exception:

        return []

    return sorted(
        matching_paths,
        key=lambda path: path.name.lower()
    )




def legacy_preset_path_for_spool(
    spool
):

    settings = load_settings()

    preset_name = build_preset_name(
        spool,
        settings
    )

    filament_dir = (
        active_orca_filament_directory()
    )

    if filament_dir is None:

        return None

    return (
        filament_dir /
        f"{preset_name}.json"
    )


def normalized_preset_file_key(
    value
):

    if isinstance(
        value,
        Path
    ):

        value = value.name

    return str(
        value
        or ""
    ).strip().lower()


def validate_preset_inheritance(preset_path):
    """Validate an existing preset's parent against Orca's loaded catalog."""
    try:
        preset_data = json.loads(
            Path(preset_path).read_text(
                encoding="utf-8"
            )
        )
    except Exception as exc:
        return {
            "status": "inheritance_unverified",
            "parent": "",
            "message": "The preset could not be read for inheritance validation: " + sanitized_log_text(exc)
        }

    parent = str(
        preset_data.get(
            "inherits",
            ""
        )
        or ""
    ).strip()

    if not parent:
        return {
            "status": "inheritance_omitted",
            "parent": "",
            "message": "The preset does not use an inherited Orca profile."
        }

    if is_known_generic_system_parent(parent):
        return {"status":"inheritance_current", "parent":parent, "known_generic_parent":True,
                "compatible_with_current_printer":None,
                "message":"The preset uses a known Orca generic system parent. Add Filament visibility is not required."}
    catalog = loaded_orca_filament_parent_records()
    if not catalog.get("available", False):
        return {
            "status": "inheritance_unverified",
            "parent": parent,
            "message": "The inherited profile could not be verified because the Orca parent catalog API is unavailable."
        }

    exact = None
    for record in catalog.get("records", []):
        if str(record.get("name", "")) == parent:
            exact = record
            break

    if exact is None:
        material_type = preset_data.get("filament_type", [])
        if isinstance(material_type, list) and material_type:
            material_type = material_type[0]
        resolution = resolve_orca_inheritance(
            material_type,
            "base_material"
        )
        suggested = str(
            resolution.get(
                "resolved",
                ""
            )
            or ""
        ).strip()
        message = (
            "The inherited Orca profile '" + parent + "' is not enabled or available."
        )
        if suggested and suggested != parent:
            message += (
                " Suggested replacement: '" + suggested + "'. "
                "Use Preview SpoolMan Changes to review and update the preset."
            )
        else:
            message += (
                " Enable an appropriate generic parent through OrcaSlicer's Add Filament dialog, "
                "then preview the preset again."
            )
        return {
            "status": "invalid_inheritance",
            "parent": parent,
            "suggested_parent": suggested,
            "message": message
        }

    compatible = exact.get("is_compatible")
    return {
        "status": "inheritance_current",
        "parent": parent,
        "compatible_with_current_printer": compatible,
        "message": (
            "The inherited Orca profile is loaded and available."
            if compatible is not False
            else
            "The inherited Orca profile is loaded. OrcaSlicer currently marks it incompatible with the selected printer; this does not invalidate the managed preset."
        )
    }


def managed_profile_health_record(
    spool_id,
    preset_path,
    index_data
):

    indexed_profile = (
        indexed_profile_for_preset_path(
            index_data,
            spool_id,
            preset_path
        )
    )

    record = managed_preset_record(
        preset_path
    )

    result = {
        "preset_file":
            preset_path.name,

        "preset_name":
            record.get(
                "preset_name",
                ""
            ),

        "preset_path":
            preset_path,

        "indexed_profile":
            indexed_profile,

        "status":
            "current",

        "label":
            "Current",

        "message":
            (
                "The managed preset contains the "
                "correct SpoolMan ID."
            )
    }

    if indexed_profile is None:

        result["status"] = (
            "managed_unindexed"
        )

        result["label"] = (
            "Managed, not indexed"
        )

        result["message"] = (
            "The managed preset exists, but no "
            "matching index profile was found."
        )

        return result

    validation = validate_index_profile_entry(
        spool_id,
        indexed_profile
    )

    validation_status = validation.get(
        "status",
        "invalid"
    )

    if validation_status != "current":

        result["status"] = (
            validation_status
        )

        result["label"] = {
            "missing":
                "Preset missing",

            "moved_or_renamed":
                "Moved or renamed",

            "ambiguous":
                "Ambiguous profile",

            "unmanaged":
                "Management marker missing",

            "id_mismatch":
                "Spool ID mismatch",

            "invalid_inheritance":
                "Inherited profile unavailable",

            "inheritance_incompatible":
                "Inherited profile incompatible",

            "invalid":
                "Invalid index profile"
        }.get(
            validation_status,
            "Profile warning"
        )

        result["message"] = validation.get(
            "message",
            ""
        )

    if result.get("status") == "current":

        inheritance_health = validate_preset_inheritance(
            preset_path
        )

        inheritance_status = str(
            inheritance_health.get(
                "status",
                "inheritance_unverified"
            )
        )

        result["inheritance"] = inheritance_health

        if inheritance_status == "invalid_inheritance":

            result["status"] = "invalid_inheritance"
            result["label"] = "Inherited profile unavailable"
            result["message"] = inheritance_health.get(
                "message",
                "The preset references an unavailable Orca parent profile."
            )

    return result


def missing_index_profile_health_record(
    spool_id,
    indexed_profile
):

    validation = validate_index_profile_entry(
        spool_id,
        indexed_profile
    )

    status = validation.get(
        "status",
        "invalid"
    )

    return {
        "preset_file":
            str(
                indexed_profile.get(
                    "preset_file",
                    ""
                )
            ),

        "preset_name":
            str(
                indexed_profile.get(
                    "preset_name",
                    ""
                )
            ),

        "preset_path":
            validation.get(
                "preset_path"
            ),

        "indexed_profile":
            indexed_profile,

        "status":
            status,

        "label":
            {
                "current":
                    "Current",

                "missing":
                    "Preset missing",

                "moved_or_renamed":
                    "Moved or renamed",

                "ambiguous":
                    "Ambiguous profile",

                "unmanaged":
                    "Management marker missing",

                "id_mismatch":
                    "Spool ID mismatch",

                "invalid":
                    "Invalid index profile"
            }.get(
                status,
                "Profile warning"
            ),

        "message":
            validation.get(
                "message",
                ""
            )
    }


def profile_health_records_for_spool(
    spool
):

    spool_id = str(
        spool.get(
            "id",
            ""
        )
    ).strip()

    if not spool_id:

        return []

    index_data = load_import_index()

    managed_paths = (
        find_all_managed_presets_for_spool(
            spool_id
        )
    )

    indexed_profiles = (
        import_index_profiles_for_spool(
            index_data,
            spool_id
        )
    )

    health_records = []

    matched_index_files = set()

    for preset_path in managed_paths:

        health_record = (
            managed_profile_health_record(
                spool_id,
                preset_path,
                index_data
            )
        )

        health_records.append(
            health_record
        )

        indexed_profile = health_record.get(
            "indexed_profile"
        )

        if isinstance(
            indexed_profile,
            dict
        ):

            matched_index_files.add(
                normalized_preset_file_key(
                    indexed_profile.get(
                        "preset_file",
                        ""
                    )
                )
            )

    for indexed_profile in indexed_profiles:

        indexed_file = (
            normalized_preset_file_key(
                indexed_profile.get(
                    "preset_file",
                    ""
                )
            )
        )

        if indexed_file in matched_index_files:

            continue

        health_records.append(
            missing_index_profile_health_record(
                spool_id,
                indexed_profile
            )
        )

    health_records.sort(
        key=lambda record: (
            normalized_preset_file_key(
                record.get(
                    "preset_file",
                    ""
                )
            )
        )
    )

    return health_records


PROFILE_STATUS_SEVERITY = {
    "current":
        0,

    "legacy":
        1,

    "managed_unindexed":
        2,

    "moved_or_renamed":
        2,

    "missing":
        3,

    "ambiguous":
        3,

    "unmanaged":
        3,

    "id_mismatch":
        4,

    "invalid_inheritance":
        3,

    "inheritance_incompatible":
        2,

    "invalid":
        4
}


def profile_health_severity(
    status
):

    return PROFILE_STATUS_SEVERITY.get(
        str(
            status
        ),
        4
    )


def summarize_profile_health_records(
    spool_id,
    health_records
):

    if not health_records:

        return {
            "status":
                "not_imported",

            "label":
                "Not imported",

            "message":
                "No imported preset was found.",

            "profile_count":
                0,

            "profiles":
                []
        }

    status_counts = {}

    for record in health_records:

        status = str(
            record.get(
                "status",
                "invalid"
            )
        )

        status_counts[status] = (
            status_counts.get(
                status,
                0
            )
            +
            1
        )

    worst_record = max(
        health_records,
        key=lambda record: (
            profile_health_severity(
                record.get(
                    "status"
                )
            )
        )
    )

    profile_count = len(
        health_records
    )

    message_lines = [
        (
            f"Spool {spool_id} has "
            f"{profile_count} managed/indexed profile(s)."
        )
    ]

    for record in health_records:

        message_lines.append(
            (
                f"{record.get('preset_file', '')}: "
                f"{record.get('label', '')}"
            )
        )

    if profile_count == 1:

        return {
            "status":
                worst_record.get(
                    "status",
                    "invalid"
                ),

            "label":
                worst_record.get(
                    "label",
                    "Profile warning"
                ),

            "message":
                worst_record.get(
                    "message",
                    ""
                ),

            "profile_count":
                1,

            "profiles":
                health_records,

            "status_counts":
                status_counts
        }

    warning_count = sum(
        count
        for status, count in status_counts.items()
        if profile_health_severity(
            status
        ) > 0
    )

    if warning_count == 0:

        status = "multiple_current"

        label = (
            f"Multiple profiles ({profile_count})"
        )

    else:

        status = "multiple_warning"

        label = (
            f"Multiple profiles: "
            f"{warning_count} warning(s)"
        )

    return {
        "status":
            status,

        "label":
            label,

        "message":
            "\n".join(
                message_lines
            ),

        "profile_count":
            profile_count,

        "profiles":
            health_records,

        "status_counts":
            status_counts,

        "worst_status":
            worst_record.get(
                "status",
                "invalid"
            )
    }





















def profile_health_for_spool(
    spool
):

    spool_id = str(
        spool.get(
            "id",
            ""
        )
    ).strip()

    if not spool_id:

        return {
            "status":
                "invalid_spool",

            "label":
                "Invalid spool",

            "message":
                "The SpoolMan record has no spool ID.",

            "profile_count":
                0,

            "profiles":
                []
        }

    health_records = (
        profile_health_records_for_spool(
            spool
        )
    )

    if health_records:

        return summarize_profile_health_records(
            spool_id,
            health_records
        )

    legacy_path = (
        legacy_preset_path_for_spool(
            spool
        )
    )

    if (
        legacy_path is not None
        and legacy_path.exists()
    ):

        detected_id = (
            preset_managed_spool_id(
                legacy_path
            )
        )

        if (
            detected_id is not None
            and detected_id != spool_id
        ):

            return {
                "status":
                    "id_mismatch",

                "label":
                    "Spool ID mismatch",

                "message":
                    (
                        "The filename matches this spool, "
                        f"but the preset contains SpoolMan "
                        f"spool ID {detected_id} instead of "
                        f"{spool_id}."
                    ),

                "profile_count":
                    1,

                "profiles":
                    []
            }

        return {
            "status":
                "legacy",

            "label":
                "Legacy imported",

            "message":
                (
                    "A filename-matched preset exists, "
                    "but it does not contain stable "
                    "SpoolMan identity markers."
                ),

            "profile_count":
                1,

            "profiles":
                []
        }

    return {
        "status":
            "not_imported",

        "label":
            "Not imported",

        "message":
            "No imported preset was found.",

        "profile_count":
            0,

        "profiles":
            []
    }




















def unwrap_spoolman_extra_value(value):
    if isinstance(value, dict):
        for key in ("value", "value_num", "value_int", "value_float", "value_str"):
            if key in value:
                return value.get(key)
    return value


def first_spoolman_value(containers, aliases):
    for container in containers:
        if not isinstance(container, dict):
            continue
        extra = container.get("extra", {})
        sources = [container]
        if isinstance(extra, dict):
            sources.append(extra)
        for source in sources:
            for alias in aliases:
                if alias in source:
                    value = unwrap_spoolman_extra_value(source.get(alias))
                    if value not in (None, ""):
                        return value
    return None


def validated_numeric_text(value, minimum, maximum):
    try:
        number = float(value)
    except Exception:
        return None
    if not math.isfinite(number):
        return None
    if number < minimum or number > maximum:
        return None
    if number.is_integer():
        return str(int(number))
    return ("%.6f" % number).rstrip("0").rstrip(".")


def mapped_spoolman_value(spool, source):
    source = str(source or "").strip()
    if not source:
        return None
    parts = source.split(".")
    if not parts or parts[0] not in {"spool", "filament", "vendor"}:
        return None
    value = spool
    if parts[0] == "filament":
        value = spool.get("filament", {})
    elif parts[0] == "vendor":
        value = spool.get("filament", {}).get("vendor", {})
    parts = parts[1:]
    for part in parts:
        if not isinstance(value, dict) or part not in value:
            return None
        value = value.get(part)
    return decode_spoolman_extra_value(value)


def mapped_orca_preset_fields(spool, settings=None):
    settings = settings or load_settings()
    mappings = settings.get("field_mappings", RECOMMENDED_FIELD_MAPPINGS)
    result = {}
    for target, bounds in FIELD_MAPPING_RANGES.items():
        source = mappings.get(target, RECOMMENDED_FIELD_MAPPINGS.get(target, ""))
        text = validated_numeric_text(mapped_spoolman_value(spool, source), *bounds)
        if text is not None:
            result[target] = [text]
    return result


def expanded_orca_preset_fields(spool):
    return mapped_orca_preset_fields(spool)

def normalize_inheritance_behavior(value):
    value = str(value or "best_match").strip().lower()
    return value if value in {"best_match", "base_material", "exact", "none"} else "best_match"

def loaded_orca_filament_parent_records():
    result = {"available": False, "records": [], "error": ""}
    try:
        get_bundle = safe_nested_attribute(orca, "host", "preset_bundle")
        if not callable(get_bundle): return result
        collection = getattr(get_bundle(), "filaments", None)
        names = collection.preset_names() if collection is not None and callable(getattr(collection, "preset_names", None)) else []
        for raw_name in names or []:
            name = str(raw_name or "").strip()
            if not name: continue
            preset = None
            try: preset = collection.find_preset(name)
            except Exception: pass
            def read_flag(key, default):
                try:
                    value = getattr(preset, key)
                    return bool(value() if callable(value) else value)
                except Exception: return default
            result["records"].append({"name": name, "is_system": read_flag("is_system", "@System" in name), "is_visible": read_flag("is_visible", True), "is_compatible": read_flag("is_compatible", None)})
        result["available"] = True
    except Exception as exc:
        result["error"] = sanitized_log_text(exc)
    return result

def normalized_parent_key(value):
    text = re.sub(r"\s*@system\s*$", "", str(value or "").strip().lower())
    return re.sub(r"\s+", " ", re.sub(r"[_-]+", " ", text)).strip()

# Known Orca generic base parents remain valid even when not exposed by
# preset_names() or selected in Add Filament. Keep this list conservative.
KNOWN_GENERIC_SYSTEM_PARENTS = {
 "ABS":"Generic ABS @System", "ASA":"Generic ASA @System", "BVOH":"Generic BVOH @System",
 "COPE":"Generic CoPE @System", "EVA":"Generic EVA @System", "HIPS":"Generic HIPS @System",
 "PA":"Generic PA @System", "PC":"Generic PC @System", "PCTG":"Generic PCTG @System",
 "PE":"Generic PE @System", "PETG":"Generic PETG @System", "PHA":"Generic PHA @System",
 "PLA":"Generic PLA @System", "PP":"Generic PP @System", "PPA":"Generic PPA @System",
 "PVA":"Generic PVA @System", "SBS":"Generic SBS @System", "TPE":"Generic TPU @System",
 "TPU":"Generic TPU @System",
}

def known_generic_system_parent(material):
    return KNOWN_GENERIC_SYSTEM_PARENTS.get(base_material_family(material), "")

def is_known_generic_system_parent(parent):
    key = normalized_parent_key(parent)
    return any(normalized_parent_key(value) == key for value in KNOWN_GENERIC_SYSTEM_PARENTS.values())

def base_material_family(material):
    text = normalized_parent_key(material).upper()
    for prefix, family in (("PETG","PETG"),("PLA","PLA"),("ASA","ASA"),("ABS","ABS"),("TPU","TPU"),("TPE","TPE"),("PCTG","PCTG"),("PC","PC"),("PVA","PVA"),("HIPS","HIPS"),("BVOH","BVOH"),("COPE","COPE"),("EVA","EVA"),("PPA","PPA"),("PHA","PHA"),("SBS","SBS"),("NYLON","PA"),("PA","PA"),("PP","PP"),("PE","PE")):
        if text == prefix or text.startswith(prefix + " "): return family
    return text.split()[0] if text else ""

def resolve_orca_inheritance(material, behavior=None):
    behavior = normalize_inheritance_behavior(behavior or load_settings().get("inheritance_behavior"))
    material = str(material or "").strip()
    requested = "Generic " + material + " @System" if material else ""
    catalog = loaded_orca_filament_parent_records()
    records = [r for r in catalog.get("records", []) if r.get("is_visible", True)]
    by_name = {r["name"]: r for r in records}
    def usable(record): return bool(record and record.get("is_system", "@System" in record.get("name", "")))
    def done(name="", status="parent_unavailable", message=""):
        record = by_name.get(name, {})
        return {"requested": requested, "resolved": name, "status": status, "message": message, "catalog_available": catalog.get("available", False), "compatible": record.get("is_compatible")}
    if behavior == "none" or not material: return done(status="omitted", message="Inheritance is disabled.")
    if behavior in {"best_match", "exact"}:
        if usable(by_name.get(requested)): return done(requested, "exact_match", "Exact Orca system parent selected.")
        matches = [r for r in records if normalized_parent_key(r["name"]) == normalized_parent_key(requested) and usable(r)]
        if len(matches) == 1: return done(matches[0]["name"], "normalized_match", "Normalized exact parent selected.")
        if behavior == "exact": return done(status="exact_unavailable", message="Exact parent unavailable; inheritance omitted.")
    base = known_generic_system_parent(material)
    if base:
        if usable(by_name.get(base)): return done(base, "base_material_fallback", "Known Orca generic base-material parent selected.")
        matches = [r for r in records if normalized_parent_key(r["name"]) == normalized_parent_key(base) and usable(r)]
        if len(matches) == 1: return done(matches[0]["name"], "base_material_fallback", "Known Orca generic base-material parent selected.")
        return done(base, "known_generic_base_fallback", "Known Orca generic base-material parent selected; Add Filament visibility is not required.")
    return done(message="No conservative generic base parent is defined for this material; inheritance omitted.")

def generate_preview_preset(spool):

    settings = load_settings()

    filament = spool["filament"]

    material = str(
        filament.get(
            "material",
            ""
        )
        or ""
    ).strip()

    material_family = (
        base_material_family(
            material
        )
        or material
        or "Unknown"
    )

    inheritance = (
        resolve_orca_inheritance(
            material,
            settings.get(
                "inheritance_behavior",
                "best_match"
            )
        )
    )

    preset_name = build_preset_name(
        spool,
        settings
    )

    preset = {

        "name":
            preset_name,

        "filament_settings_id":
            [
                preset_name
            ],

        "filament_vendor":
            [
                filament["vendor"]["name"]
            ],

        # Always write the material family explicitly. If inheritance is
        # omitted or unavailable, OrcaSlicer otherwise falls back to PLA.
        "filament_type":
            [
                material_family
            ],

        "default_filament_colour":
            [
                "#" +
                filament.get(
                    "color_hex",
                    "FFFFFF"
                )
            ],

        "filament_cost":
            [
                str(
                    filament.get(
                        "price",
                        0
                    )
                )
            ],

        "filament_start_gcode":
            [
                build_managed_start_gcode(
                    spool,
                    settings
                )
            ],

        "filament_end_gcode":
            [
                "; filament end gcode\nCLEAR_ACTIVE_SPOOL"
            ],

        "from":
            "User",

        **mapped_orca_preset_fields(
            spool,
            settings
        ),

        "version":
            "2.5.0.0"
    }

    resolved_parent = str(
        inheritance.get(
            "resolved",
            ""
        )
        or ""
    ).strip()

    if resolved_parent:

        preset["inherits"] = (
            resolved_parent
        )

    return preset



def is_imported(spool):

    health = profile_health_for_spool(
        spool
    )

    return health.get(
        "status"
    ) in {
        "current",
        "legacy",
        "managed_unindexed",
        "moved_or_renamed",
        "id_mismatch",
        "multiple_current",
        "multiple_warning"
    }





def find_existing_preset_for_spool(
    spool,
    generated_path
):

    spool_id = spool.get(
        "id"
    )

    managed_preset_path = (
        find_managed_preset_for_spool(
            spool_id
        )
    )

    if managed_preset_path is not None:

        return managed_preset_path

    if generated_path.exists():

        return generated_path

    return None


def overwrite_target_for_spool(
    spool
):

    spool_id = str(
        spool.get(
            "id",
            ""
        )
        or ""
    ).strip()

    if not spool_id:

        return {
            "success":
                False,

            "status":
                "invalid_spool",

            "path":
                None,

            "message":
                "The SpoolMan spool has no valid ID."
        }

    index_data = load_import_index()

    indexed_profiles = (
        import_index_profiles_for_spool(
            index_data,
            spool_id
        )
    )

    managed_paths = (
        find_all_managed_presets_for_spool(
            spool_id
        )
    )

    if len(indexed_profiles) > 1:

        primary_summary = (
            primary_profile_summary_for_spool(
                index_data,
                spool_id
            )
        )

        primary_profile = primary_summary.get(
            "primary_profile"
        )

        if not isinstance(
            primary_profile,
            dict
        ):

            return {
                "success":
                    False,

                "status":
                    "target_required",

                "path":
                    None,

                "message":
                    (
                        f"Spool {spool_id} has multiple "
                        "indexed profiles, but no valid "
                        "default update target is selected."
                    )
            }

        primary_identifier = (
            primary_profile.get(
                "profile_id"
            )
            or
            primary_profile.get(
                "preset_file",
                ""
            )
        )

        validation = (
            validate_primary_profile_selection(
                index_data,
                spool_id,
                primary_identifier
            )
        )

        if not validation.get(
            "valid",
            False
        ):

            return {
                "success":
                    False,

                "status":
                    "target_invalid",

                "path":
                    None,

                "profile":
                    primary_profile,

                "message":
                    (
                        f"The default update target for "
                        f"spool {spool_id} is unavailable "
                        "or invalid. "
                        +
                        validation.get(
                            "message",
                            ""
                        )
                    )
            }

        target_path = validation.get(
            "preset_path"
        )

        if target_path is None:

            return {
                "success":
                    False,

                "status":
                    "target_invalid",

                "path":
                    None,

                "profile":
                    primary_profile,

                "message":
                    (
                        f"The default update target for "
                        f"spool {spool_id} has no valid "
                        "preset path."
                    )
            }

        return {
            "success":
                True,

            "status":
                "primary_profile",

            "path":
                target_path,

            "profile":
                primary_profile,

            "message":
                (
                    "The selected default update target "
                    "will be overwritten."
                )
        }

    if len(indexed_profiles) == 1:

        indexed_profile = (
            indexed_profiles[0]
        )

        validation = (
            validate_index_profile_entry(
                spool_id,
                indexed_profile
            )
        )

        validation_status = validation.get(
            "status",
            "invalid"
        )

        if validation_status != "current":

            return {
                "success":
                    False,

                "status":
                    "target_invalid",

                "path":
                    None,

                "profile":
                    indexed_profile,

                "message":
                    (
                        f"The indexed update target for "
                        f"spool {spool_id} is unavailable "
                        "or invalid. "
                        +
                        validation.get(
                            "message",
                            ""
                        )
                    )
            }

        target_path = validation.get(
            "preset_path"
        )

        if target_path is None:

            return {
                "success":
                    False,

                "status":
                    "target_invalid",

                "path":
                    None,

                "profile":
                    indexed_profile,

                "message":
                    (
                        f"The indexed update target for "
                        f"spool {spool_id} has no valid "
                        "preset path."
                    )
            }

        return {
            "success":
                True,

            "status":
                "single_indexed_profile",

            "path":
                target_path,

            "profile":
                indexed_profile,

            "message":
                (
                    "The spool has one indexed profile, "
                    "which will be overwritten."
                )
        }

    if len(managed_paths) > 1:

        return {
            "success":
                False,

            "status":
                "target_required",

            "path":
                None,

            "message":
                (
                    f"Spool {spool_id} has multiple "
                    "managed profiles that are not "
                    "represented in the import index. "
                    "Rebuild the index and select a "
                    "default update target before "
                    "overwriting."
                )
        }

    if len(managed_paths) == 1:

        return {
            "success":
                True,

            "status":
                "single_unindexed_profile",

            "path":
                managed_paths[0],

            "message":
                (
                    "The spool has one managed profile, "
                    "which will be overwritten."
                )
        }

    return {
        "success":
            True,

        "status":
            "no_existing_profile",

        "path":
            None,

        "message":
            "No existing managed profile was found."
    }


def unique_preset_identity(
    base_name
):

    filament_dir = (
        require_orca_filament_directory()
    )

    clean_base_name = str(
        base_name
    ).strip()

    if not clean_base_name:

        raise ValueError(
            "Base preset name cannot be empty."
        )

    counter = 2

    while True:

        candidate_name = (
            f"{clean_base_name} "
            f"({counter})"
        )

        candidate_path = (
            filament_dir /
            f"{candidate_name}.json"
        )

        if not candidate_path.exists():

            return (
                candidate_name,
                candidate_path
            )

        counter += 1



def set_preset_identity(
    preset,
    preset_name
):

    if not isinstance(
        preset,
        dict
    ):

        raise ValueError(
            "Preset data must be a dictionary."
        )

    clean_name = str(
        preset_name
    ).strip()

    if not clean_name:

        raise ValueError(
            "Preset name cannot be empty."
        )

    preset["name"] = clean_name

    preset["filament_settings_id"] = [
        clean_name
    ]

    return preset




def merge_managed_preset_fields(
    existing_preset,
    generated_preset
):

    if not isinstance(
        existing_preset,
        dict
    ):

        raise ValueError(
            "Existing preset data must be a dictionary."
        )

    if not isinstance(
        generated_preset,
        dict
    ):

        raise ValueError(
            "Generated preset data must be a dictionary."
        )

    merged_preset = dict(
        existing_preset
    )

    existing_name = str(
        existing_preset.get(
            "name",
            ""
        )
        or ""
    ).strip()

    if not existing_name:

        existing_name = str(
            generated_preset.get(
                "name",
                ""
            )
            or ""
        ).strip()

    for field_name in (
        SPOOLMAN_MANAGED_PRESET_FIELDS
    ):

        if field_name in generated_preset:

            merged_preset[
                field_name
            ] = generated_preset[
                field_name
            ]

    if existing_name:

        set_preset_identity(
            merged_preset,
            existing_name
        )

    merged_preset["from"] = (
        existing_preset.get(
            "from",
            generated_preset.get(
                "from",
                "User"
            )
        )
    )

    merged_preset["version"] = (
        generated_preset.get(
            "version",
            existing_preset.get(
                "version",
                ""
            )
        )
    )

    return merged_preset


def load_existing_preset_for_merge(
    preset_path
):

    try:

        preset_data = json.loads(
            preset_path.read_text(
                encoding="utf-8"
            )
        )

    except Exception as exc:

        return {
            "success":
                False,

            "preset":
                None,

            "message":
                (
                    "The existing preset could not "
                    "be read.\n\n"
                    +
                    str(
                        exc
                    )
                )
        }

    if not isinstance(
        preset_data,
        dict
    ):

        return {
            "success":
                False,

            "preset":
                None,

            "message":
                (
                    "The existing preset JSON is "
                    "not a valid preset object."
                )
        }

    return {
        "success":
            True,

        "preset":
            preset_data,

        "message":
            "The existing preset was loaded."
    }





def backup_preset_file(preset_path, reason="overwrite"):

    preset_path = Path(preset_path)
    active_dir = active_orca_filament_directory()

    if active_dir is None:
        return {"success": False, "message": "The Orca filament folder is not configured."}

    try:
        resolved_path = preset_path.resolve()
        resolved_dir = Path(active_dir).resolve()
    except Exception as exc:
        return {"success": False, "message": "The preset path could not be verified: " + str(exc)}

    if resolved_path.parent != resolved_dir or resolved_path.suffix.lower() != ".json":
        return {"success": False, "message": "The preset is outside the active Orca filament folder."}

    if not resolved_path.is_file():
        return {"success": False, "message": "The preset file does not exist."}

    try:
        content = json.loads(resolved_path.read_text(encoding="utf-8"))
    except Exception as exc:
        return {"success": False, "message": "The preset could not be read as JSON: " + str(exc)}

    PRESET_BACKUP_DIR.mkdir(parents=True, exist_ok=True)
    timestamp = datetime.now().strftime("%Y%m%d_%H%M%S_%f")
    safe_stem = "".join(character if character.isalnum() or character in "-_" else "_" for character in resolved_path.stem)
    backup_path = PRESET_BACKUP_DIR / f"{timestamp}_{safe_stem}.presetbak.json"
    payload = {
        "backup_version": 1,
        "created_at": datetime.now().isoformat(timespec="seconds"),
        "reason": str(reason or "overwrite"),
        "original_path": str(resolved_path),
        "original_name": resolved_path.name,
        "preset": content
    }
    backup_path.write_text(json.dumps(payload, indent=2), encoding="utf-8")

    backups = sorted(PRESET_BACKUP_DIR.glob("*.presetbak.json"), key=lambda item: item.stat().st_mtime, reverse=True)
    for old_backup in backups[PRESET_BACKUP_RETENTION:]:
        try:
            old_backup.unlink()
        except Exception:
            pass

    return {"success": True, "backup_path": backup_path, "message": "Preset backup created."}


def preset_backup_information():

    backups = []
    if PRESET_BACKUP_DIR.is_dir():
        for backup_path in sorted(PRESET_BACKUP_DIR.glob("*.presetbak.json"), key=lambda item: item.stat().st_mtime, reverse=True):
            try:
                payload = json.loads(backup_path.read_text(encoding="utf-8"))
                backups.append({
                    "backup_path": str(backup_path),
                    "created_at": str(payload.get("created_at", "")),
                    "reason": str(payload.get("reason", "")),
                    "original_path": str(payload.get("original_path", "")),
                    "original_name": str(payload.get("original_name", ""))
                })
            except Exception:
                continue
    return backups


def format_preset_backup_report(backups):

    lines = ["Preset Backups", "", "Backup folder:", str(PRESET_BACKUP_DIR), "", f"Valid backups: {len(backups)}"]
    for index, backup in enumerate(backups[:15], start=1):
        lines.extend([
            "",
            f"{index}. {backup.get('original_name', 'Unknown preset')}",
            "Created: " + backup.get("created_at", ""),
            "Reason: " + backup.get("reason", ""),
            "Original path: " + backup.get("original_path", "")
        ])
    if len(backups) > 15:
        lines.extend(["", f"{len(backups) - 15} additional backup(s) are not shown."])
    lines.extend(["", "The newest valid backup is used by Restore Latest Preset Backup."])
    return "\n".join(lines)


def restore_latest_preset_backup():

    backups = preset_backup_information()
    if not backups:
        return {"success": False, "message": "No valid preset backups are available."}

    backup_path = Path(backups[0]["backup_path"])
    try:
        payload = json.loads(backup_path.read_text(encoding="utf-8"))
        preset = payload.get("preset")
        target_path = Path(payload.get("original_path", ""))
        if not isinstance(preset, dict):
            raise ValueError("The backup does not contain a preset object.")
    except Exception as exc:
        return {"success": False, "message": "The newest backup could not be validated: " + str(exc)}

    active_dir = active_orca_filament_directory()
    if active_dir is None:
        return {"success": False, "message": "The Orca filament folder is not configured."}

    try:
        resolved_target = target_path.resolve()
        resolved_dir = Path(active_dir).resolve()
    except Exception as exc:
        return {"success": False, "message": "The restore path could not be verified: " + str(exc)}

    if resolved_target.parent != resolved_dir or resolved_target.suffix.lower() != ".json":
        return {"success": False, "message": "The backup target is outside the active Orca filament folder."}

    safety_backup = None
    if resolved_target.exists():
        safety_backup = backup_preset_file(resolved_target, reason="pre_restore")
        if not safety_backup.get("success", False):
            return {"success": False, "message": "The current preset could not be backed up before restore. " + safety_backup.get("message", "")}

    temporary_path = resolved_target.with_suffix(".restore.tmp")
    try:
        temporary_path.write_text(json.dumps(preset, indent=2), encoding="utf-8")
        verified = json.loads(temporary_path.read_text(encoding="utf-8"))
        if not isinstance(verified, dict):
            raise ValueError("The restored preset did not validate as a JSON object.")
        temporary_path.replace(resolved_target)
    except Exception as exc:
        try:
            if temporary_path.exists():
                temporary_path.unlink()
        except Exception:
            pass
        return {"success": False, "message": "The preset restore failed: " + str(exc)}

    return {
        "success": True,
        "restored_path": str(resolved_target),
        "backup_path": str(backup_path),
        "safety_backup_path": str((safety_backup or {}).get("backup_path", "")),
        "message": "The latest preset backup was restored successfully."
    }


PROFILE_STATUS_CURRENT = "current"
PROFILE_STATUS_MISSING = "missing"
PROFILE_STATUS_MOVED = "moved_or_renamed"
PROFILE_STATUS_AMBIGUOUS = "ambiguous"
PROFILE_STATUS_UNMANAGED = "unmanaged"
PROFILE_STATUS_ID_MISMATCH = "id_mismatch"
PROFILE_STATUS_INVALID = "invalid"
PROFILE_STATUS_LOCALLY_MODIFIED = "locally_modified"


def normalize_profile_status(value):
    """Normalize legacy and current health labels to one stable vocabulary."""
    status = str(value or "").strip().lower()
    aliases = {
        "ok": PROFILE_STATUS_CURRENT,
        "healthy": PROFILE_STATUS_CURRENT,
        "valid": PROFILE_STATUS_CURRENT,
        "not_found": PROFILE_STATUS_MISSING,
        "preset_missing": PROFILE_STATUS_MISSING,
        "moved": PROFILE_STATUS_MOVED,
        "moved_profile": PROFILE_STATUS_MOVED,
        "path_mismatch": PROFILE_STATUS_MOVED,
        "preset_moved": PROFILE_STATUS_MOVED,
        "modified": PROFILE_STATUS_LOCALLY_MODIFIED,
        "modified_locally": PROFILE_STATUS_LOCALLY_MODIFIED,
        "marker_mismatch": PROFILE_STATUS_LOCALLY_MODIFIED,
        "spool_id_mismatch": PROFILE_STATUS_ID_MISMATCH,
    }
    return aliases.get(status, status or PROFILE_STATUS_INVALID)


def build_profile_synchronization_preview(spools):

    field_labels = {
        "default_filament_colour": "Color",
        "filament_cost": "Cost",
        "filament_density": "Density",
        "filament_diameter": "Diameter",
        "filament_flow_ratio": "Flow ratio",
        "filament_max_volumetric_speed": "Maximum volumetric speed",
        "filament_end_gcode": "End G-code",
        "filament_start_gcode": "Start G-code",
        "filament_vendor": "Vendor",
        "inherits": "Inherited profile",
        "nozzle_temperature": "Nozzle temperature",
        "nozzle_temperature_initial_layer": "Initial-layer nozzle temperature",
        "textured_plate_temp": "Textured plate temperature",
        "textured_plate_temp_initial_layer": "Initial textured plate temperature",
        "cool_plate_temp": "Cool plate temperature",
        "cool_plate_temp_initial_layer": "Initial cool plate temperature",
        "eng_plate_temp": "Engineering plate temperature",
        "eng_plate_temp_initial_layer": "Initial engineering plate temperature",
        "hot_plate_temp": "Smooth/high-temperature plate temperature",
        "hot_plate_temp_initial_layer": "Initial smooth/high-temperature plate temperature"
    }

    results = []
    counts = {
        "up_to_date": 0,
        "spoolman_changed": 0,
        "preset_missing": 0,
        "preset_moved": 0,
        "preset_modified_locally": 0,
        "cannot_compare": 0
    }

    filament_dir = active_orca_filament_directory()

    for spool in spools:
        spool_id = str(spool.get("id", ""))
        proposed = generate_preview_preset(spool)
        generated_path = (
            filament_dir / (proposed["name"] + ".json")
            if filament_dir is not None
            else None
        )
        existing_path = (
            find_existing_preset_for_spool(spool, generated_path)
            if generated_path is not None
            else None
        )
        health = profile_health_for_spool(spool)
        health_status = normalize_profile_status(health.get("status", ""))

        item = {
            "spool_id": spool_id,
            "name": proposed.get("name", "Unnamed preset"),
            "preset_path": str(existing_path or generated_path or ""),
            "status": "cannot_compare",
            "label": "Cannot compare",
            "message": "The preset could not be compared safely.",
            "changed_fields": []
        }

        if existing_path is None or not existing_path.exists():
            if health_status == PROFILE_STATUS_MOVED:
                item.update(
                    status="preset_moved",
                    label="Preset moved",
                    message="The indexed preset appears to have been moved or renamed. Relink it before updating."
                )
            else:
                item.update(
                    status="preset_missing",
                    label="Preset missing",
                    message="No existing managed preset file was found."
                )
        else:
            try:
                existing = json.loads(existing_path.read_text(encoding="utf-8"))
                if not isinstance(existing, dict):
                    raise ValueError("The preset root is not a JSON object.")

                changed_fields = []
                for field_name in sorted(SPOOLMAN_MANAGED_PRESET_FIELDS):
                    if field_name not in proposed:
                        continue
                    existing_value = existing.get(field_name)
                    proposed_value = proposed.get(field_name)
                    if existing_value != proposed_value:
                        changed_fields.append({
                            "field": field_name,
                            "label": field_labels.get(field_name, field_name),
                            "existing": existing_value,
                            "proposed": proposed_value
                        })

                item["changed_fields"] = changed_fields

                if not changed_fields:
                    item.update(
                        status="up_to_date",
                        label="Up to date",
                        message="All plugin-managed preset fields match current SpoolMan values."
                    )
                elif health_status in {PROFILE_STATUS_LOCALLY_MODIFIED, PROFILE_STATUS_ID_MISMATCH}:
                    item.update(
                        status="preset_modified_locally",
                        label="Preset modified locally",
                        message="The preset has local or identity changes and also differs from current SpoolMan values."
                    )
                else:
                    item.update(
                        status="spoolman_changed",
                        label="SpoolMan data changed",
                        message=str(len(changed_fields)) + " plugin-managed field(s) differ from current SpoolMan values."
                    )

            except Exception as exc:
                item.update(
                    status="cannot_compare",
                    label="Cannot compare",
                    message="The preset could not be read safely: " + str(exc)
                )

        counts[item["status"]] = counts.get(item["status"], 0) + 1
        results.append(item)

    return {
        "counts": counts,
        "items": results,
        "total": len(results)
    }


def format_profile_synchronization_preview(preview):

    counts = preview.get("counts", {})
    lines = [
        "Profile Synchronization Preview",
        "",
        "Spools reviewed: " + str(preview.get("total", 0)),
        "Up to date: " + str(counts.get("up_to_date", 0)),
        "SpoolMan data changed: " + str(counts.get("spoolman_changed", 0)),
        "Preset missing: " + str(counts.get("preset_missing", 0)),
        "Preset moved: " + str(counts.get("preset_moved", 0)),
        "Preset modified locally: " + str(counts.get("preset_modified_locally", 0)),
        "Cannot compare: " + str(counts.get("cannot_compare", 0))
    ]

    for item in preview.get("items", []):
        lines.extend([
            "",
            item.get("name", "Unnamed preset") + " (Spool " + item.get("spool_id", "") + ")",
            "Status: " + item.get("label", "Cannot compare"),
            "Preset: " + item.get("preset_path", ""),
            item.get("message", "")
        ])
        for field in item.get("changed_fields", []):
            lines.append(
                "  - " + field.get("label", field.get("field", "Field")) +
                ": " + repr(field.get("existing")) +
                " -> " + repr(field.get("proposed"))
            )

    lines.extend([
        "",
        "This was a read-only synchronization preview.",
        "No presets, index entries, backups, or Settings were changed."
    ])

    return "\n".join(lines)


def update_selected_managed_fields(spools, selected_fields):

    selected_fields = {
        str(field)
        for field in selected_fields
        if str(field) in SPOOLMAN_MANAGED_PRESET_FIELDS
    }

    if not selected_fields:
        return {
            "updated": [],
            "unchanged": [],
            "skipped": [],
            "failed": [{"name": "Selection", "reason": "Select at least one managed field."}]
        }

    filament_dir = active_orca_filament_directory()
    updated = []
    unchanged = []
    skipped = []
    failed = []

    for spool in spools:
        generated = generate_preview_preset(spool)
        generated_path = (
            filament_dir / (generated["name"] + ".json")
            if filament_dir is not None
            else None
        )
        existing_path = (
            find_existing_preset_for_spool(spool, generated_path)
            if generated_path is not None
            else None
        )

        if existing_path is None or not existing_path.exists():
            skipped.append({
                "name": generated.get("name", "Unnamed preset"),
                "reason": "No existing managed preset file was found."
            })
            continue

        try:
            existing = json.loads(existing_path.read_text(encoding="utf-8"))
            if not isinstance(existing, dict):
                raise ValueError("The preset root is not a JSON object.")

            changed_fields = [
                field
                for field in selected_fields
                if field in generated and existing.get(field) != generated.get(field)
            ]

            if not changed_fields:
                unchanged.append(generated.get("name", existing_path.stem))
                continue

            backup_result = backup_preset_file(
                existing_path,
                reason="selective_update"
            )
            if not backup_result.get("success", False):
                raise RuntimeError(
                    "The preset backup failed. " + backup_result.get("message", "")
                )

            updated_preset = dict(existing)
            for field in changed_fields:
                updated_preset[field] = generated[field]

            temporary_path = existing_path.with_suffix(".selective.tmp")
            temporary_path.write_text(
                json.dumps(updated_preset, indent=2),
                encoding="utf-8"
            )
            verified = json.loads(temporary_path.read_text(encoding="utf-8"))
            if not isinstance(verified, dict):
                raise ValueError("The updated preset did not validate as a JSON object.")
            temporary_path.replace(existing_path)

            record_import_in_index(
                spool,
                existing_path,
                str(updated_preset.get("name", existing_path.stem))
            )

            updated.append({
                "name": str(updated_preset.get("name", existing_path.stem)),
                "fields": sorted(changed_fields),
                "backup_path": str(backup_result.get("backup_path", ""))
            })

        except Exception as exc:
            try:
                temporary_path = existing_path.with_suffix(".selective.tmp")
                if temporary_path.exists():
                    temporary_path.unlink()
            except Exception:
                pass
            failed.append({
                "name": generated.get("name", "Unnamed preset"),
                "reason": str(exc)
            })

    return {
        "updated": updated,
        "unchanged": unchanged,
        "skipped": skipped,
        "failed": failed
    }


def format_selective_update_report(result):

    lines = [
        "Selective Profile Update",
        "",
        "Updated: " + str(len(result.get("updated", []))),
        "Already current: " + str(len(result.get("unchanged", []))),
        "Skipped: " + str(len(result.get("skipped", []))),
        "Failed: " + str(len(result.get("failed", [])))
    ]

    for item in result.get("updated", []):
        lines.extend([
            "",
            "Updated: " + item.get("name", "Unnamed preset"),
            "Fields: " + ", ".join(item.get("fields", [])),
            "Backup: " + item.get("backup_path", "")
        ])

    for item in result.get("skipped", []):
        lines.extend(["", "Skipped: " + item.get("name", "Unnamed preset"), item.get("reason", "")])

    for item in result.get("failed", []):
        lines.extend(["", "Failed: " + item.get("name", "Unnamed preset"), item.get("reason", "")])

    return "\n".join(lines)


def build_import_preview(spools):

    settings = load_settings()
    behavior = settings.get("duplicate_behavior", "skip")
    filament_dir = active_orca_filament_directory()
    items = []

    for spool in spools:
        preset = generate_preview_preset(spool)
        generated_path = (
            filament_dir / (preset["name"] + ".json")
            if filament_dir is not None
            else None
        )
        existing_path = (
            find_existing_preset_for_spool(spool, generated_path)
            if generated_path is not None
            else None
        )

        action = "create"
        target_path = generated_path
        existing_values = {}

        if existing_path is not None and existing_path.exists():
            try:
                existing_values = json.loads(
                    existing_path.read_text(encoding="utf-8")
                )
            except Exception:
                existing_values = {}

            if behavior == "skip":
                action = "skip"
                target_path = existing_path
            elif behavior == "overwrite":
                overwrite_result = overwrite_target_for_spool(spool)
                if overwrite_result.get("success", False):
                    action = "update"
                    target_path = overwrite_result.get("path")
                else:
                    action = "blocked"
                    target_path = existing_path
            else:
                action = "create_copy"

        fields = []
        for field_name, label in (
            ("filament_vendor", "Vendor"),
            ("default_filament_colour", "Color"),
            ("filament_cost", "Cost"),
            ("filament_density", "Density"),
            ("filament_diameter", "Diameter"),
            ("filament_flow_ratio", "Flow ratio"),
            ("filament_max_volumetric_speed", "Maximum volumetric speed"),
            ("nozzle_temperature", "Nozzle temperature"),
            ("textured_plate_temp", "Textured plate temperature"),
            ("cool_plate_temp", "Cool plate temperature"),
            ("eng_plate_temp", "Engineering plate temperature"),
            ("hot_plate_temp", "Smooth/high-temperature plate temperature")
        ):
            if field_name not in preset:
                continue
            proposed = preset.get(field_name, "")
            existing = existing_values.get(field_name, "")
            fields.append({
                "label": label,
                "existing": existing,
                "proposed": proposed,
                "changed": existing != proposed
            })

        inheritance = resolve_orca_inheritance(
            spool.get("filament", {}).get("material", ""),
            settings.get("inheritance_behavior", "best_match")
        )
        items.append({
            "spool_id": str(spool.get("id", "")),
            "name": preset["name"],
            "inheritance": inheritance,
            "action": action,
            "target_path": str(target_path or ""),
            "fields": fields
        })

    return {
        "duplicate_mode": behavior,
        "count": len(items),
        "items": items
    }


def transactional_write_preset_and_index(
    spool,
    path,
    preset
):
    """Atomically write one preset and its index entry with rollback."""
    path = Path(path)
    temporary_path = path.with_suffix(path.suffix + ".tmp")
    previous_preset = path.read_bytes() if path.exists() else None
    previous_index = (
        IMPORT_INDEX_FILE.read_bytes()
        if IMPORT_INDEX_FILE.exists()
        else None
    )

    try:
        serialized = json.dumps(preset, indent=2)
        temporary_path.write_text(serialized, encoding="utf-8")
        validation = json.loads(temporary_path.read_text(encoding="utf-8"))
        if not isinstance(validation, dict):
            raise ValueError("The generated preset root is not a JSON object.")
        temporary_path.replace(path)
        recorded = record_import_in_index(
            spool,
            path,
            preset["name"]
        )
        if not recorded:
            raise RuntimeError("The preset was written, but its import-index entry could not be recorded.")
        written_check = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(written_check, dict) or written_check.get("name") != preset.get("name"):
            raise RuntimeError("The written preset failed post-write verification.")
        return {"success": True, "message": "Preset and index were written."}
    except Exception as exc:
        try:
            if previous_preset is None:
                if path.exists():
                    path.unlink()
            else:
                path.write_bytes(previous_preset)
            if previous_index is None:
                if IMPORT_INDEX_FILE.exists():
                    IMPORT_INDEX_FILE.unlink()
            else:
                IMPORT_INDEX_FILE.write_bytes(previous_index)
        except Exception as rollback_exc:
            return {
                "success": False,
                "message": (
                    "The preset/index write failed and rollback was incomplete. "
                    + sanitized_log_text(exc)
                    + " Rollback error: "
                    + sanitized_log_text(rollback_exc)
                )
            }
        return {
            "success": False,
            "message": (
                "The preset and import index were restored after a write failure. "
                + sanitized_log_text(exc)
            )
        }
    finally:
        try:
            if temporary_path.exists():
                temporary_path.unlink()
        except Exception:
            pass


def import_spools(spools):

    filament_dir = (
        active_orca_filament_directory()
    )

    if filament_dir is None:

        failure_message = (
            LIVE_FILAMENT_DIR_RESULT.get(
                "message",
                (
                    "Select an Orca filament folder "
                    "in Settings before importing."
                )
            )
        )

        return {
            "written":
                [],

            "created":
                [],

            "updated":
                [],

            "skipped":
                [],

            "failed":
                [
                    {
                        "name":
                            build_preset_name(
                                spool,
                                load_settings()
                            ),

                        "spool_id":
                            str(
                                spool.get(
                                    "id",
                                    ""
                                )
                            ),

                        "reason":
                            failure_message,

                        "status":
                            "orca_folder_not_configured"
                    }
                    for spool in spools
                ]
        }

    behavior = load_settings().get(
        "duplicate_behavior",
        "skip"
    )

    if not filament_dir.is_dir():

        failure_message = (
            "The configured Orca filament folder "
            "is unavailable."
        )

        return {
            "written":
                [],

            "created":
                [],

            "updated":
                [],

            "skipped":
                [],

            "failed":
                [
                    {
                        "name":
                            build_preset_name(
                                spool,
                                load_settings()
                            ),

                        "spool_id":
                            str(
                                spool.get(
                                    "id",
                                    ""
                                )
                            ),

                        "reason":
                            failure_message,

                        "status":
                            "orca_folder_unavailable"
                    }
                    for spool in spools
                ]
        }

    written = []
    created = []
    updated = []
    skipped = []
    failed = []

    for spool in spools:

        preset = generate_preview_preset(
            spool
        )
        
        is_update = False

        generated_filename = (
            preset["name"] +
            ".json"
        )

        generated_path = (
            filament_dir /
            generated_filename
        )

        existing_path = (
            find_existing_preset_for_spool(
                spool,
                generated_path
            )
        )

        path = generated_path

        if behavior == "overwrite":

            overwrite_result = (
                overwrite_target_for_spool(
                    spool
                )
            )

            if not overwrite_result.get(
                "success",
                False
            ):

                failed.append({
                    "name":
                        preset["name"],

                    "spool_id":
                        str(
                            spool.get(
                                "id",
                                ""
                            )
                        ),

                    "reason":
                        overwrite_result.get(
                            "message",
                            (
                                "A safe overwrite target "
                                "could not be determined."
                            )
                        ),

                    "status":
                        overwrite_result.get(
                            "status",
                            "overwrite_failed"
                        )
                })

                continue

            overwrite_path = overwrite_result.get(
                "path"
            )

            if overwrite_path is not None:

                path = overwrite_path

                existing_record = (
                    managed_preset_record(
                        overwrite_path
                    )
                )

                existing_name = str(
                    existing_record.get(
                        "preset_name",
                        ""
                    )
                    or ""
                ).strip()

                if not existing_name:

                    existing_name = (
                        overwrite_path.stem
                    )

                set_preset_identity(
                    preset,
                    existing_name
                )

                existing_load_result = (
                    load_existing_preset_for_merge(
                        overwrite_path
                    )
                )

                if not existing_load_result.get(
                    "success",
                    False
                ):

                    failed.append({
                        "name":
                            existing_name,

                        "spool_id":
                            str(
                                spool.get(
                                    "id",
                                    ""
                                )
                            ),

                        "reason":
                            existing_load_result.get(
                                "message",
                                (
                                    "The existing preset could "
                                    "not be loaded safely."
                                )
                            ),

                        "status":
                            "existing_preset_invalid"
                    })

                    continue

                preset = merge_managed_preset_fields(
                    existing_load_result["preset"],
                    preset
                )

                is_update = True

        elif existing_path is not None:

            if behavior == "skip":

                skipped.append(
                    preset["name"]
                )

                continue

            if behavior == "saveasnew":

                unique_name, unique_path = (
                    unique_preset_identity(
                        preset["name"]
                    )
                )

                set_preset_identity(
                    preset,
                    unique_name
                )

                path = unique_path

        if is_update:
            backup_result = backup_preset_file(
                path,
                reason="overwrite"
            )
            if not backup_result.get("success", False):
                failed.append({
                    "name": preset["name"],
                    "spool_id": str(spool.get("id", "")),
                    "reason": "The existing preset was not overwritten because its backup failed. " + backup_result.get("message", ""),
                    "status": "preset_backup_failed"
                })
                continue

        transaction_result = (
            transactional_write_preset_and_index(
                spool,
                path,
                preset
            )
        )

        if not transaction_result.get("success", False):
            failed.append({
                "name": preset["name"],
                "spool_id": str(spool.get("id", "")),
                "reason": transaction_result.get(
                    "message",
                    "The preset and import index could not be written safely."
                ),
                "status": "transaction_failed"
            })
            continue

        written.append(
            path.stem
        )

        if is_update:

            updated.append(
                path.stem
            )

        else:

            created.append(
                path.stem
            )

    return {
        "written":
            written,

        "created":
            created,

        "updated":
            updated,

        "skipped":
            skipped,

        "failed":
            failed
    }















PAGES_BASE = getattr(
    getattr(orca, "pages", None),
    "PagesPluginCapabilityBase",
    None
)


if PAGES_BASE is not None:

    class SpoolManWebPageCapability(PAGES_BASE):

        def __init__(self):
            super().__init__()

        def get_name(self):
            return "SpoolMan"

        def get_ui(self):
            settings = load_settings()
            spoolman_url = json.dumps(
                normalize_spoolman_url(
                    settings.get("spoolman_url", "")
                ).rstrip("/")
            )
            return f"""
        <!DOCTYPE html>
        <html>
        <head>
        <meta charset="utf-8">
        <style>
        html,
        body {{
            background:#0d1b2a;
            color:white;
            font-family:Segoe UI,Arial;
            margin:0;
            padding:0;
        }}
        </style>
        </head>
        <body>
        <script>
        window.location.replace({spoolman_url});
        </script>
        </body>
        </html>
        """

    class SpoolManPageCapability(PAGES_BASE):

        def __init__(self):
            super().__init__()

        def get_name(self):
            return "SpoolMan Importer"
            
        def get_icon(self):

            icon_path = PLUGIN_ICON_FILE
            icon_path.parent.mkdir(parents=True, exist_ok=True)

            icon_path.write_text(
                """
            <svg xmlns="http://www.w3.org/2000/svg"
                 viewBox="0 0 24 24">

                <circle
                    cx="12"
                    cy="12"
                    r="8"
                    fill="none"
                    stroke="#ffffff"
                    stroke-width="2"/>

                <circle
                    cx="12"
                    cy="12"
                    r="2"
                    fill="none"
                    stroke="#ffffff"
                    stroke-width="2"/>

            </svg>
                """,
                encoding="utf-8"
            )

            return str(icon_path)

        def get_ui(self):

            settings = load_settings()

            spoolman_url = str(
                settings.get(
                    "spoolman_url",
                    ""
                )
            ).strip()

            needs_setup = not spoolman_url

            importer_panel_class = (
                "tab-panel"
                if needs_setup
                else "tab-panel active"
            )

            settings_panel_class = (
                "tab-panel active"
                if needs_setup
                else "tab-panel"
            )

            duplicate_behavior = settings.get(
                "duplicate_behavior",
                "skip"
            )

            inheritance_behavior = normalize_inheritance_behavior(
                settings.get("inheritance_behavior", "best_match")
            )

            plugin_theme = str(
                settings.get(
                    "plugin_theme",
                    "orca_dark"
                )
            )

            if plugin_theme not in {
                "orca_dark",
                "midnight",
                "graphite",
                "light"
            }:
                plugin_theme = "orca_dark"

            show_web_tab = settings.get(
                "show_spoolman_web_tab",
                True
            )

            show_importer_tab = settings.get(
                "show_spoolman_importer_tab",
                True
            )
            update_channel = normalize_update_channel(settings.get("update_channel"))
            automatic_update_checks = settings.get("automatic_update_checks", True) is True

            inventory_visible_columns = normalize_inventory_columns(
                settings.get("inventory_visible_columns")
            )

            inventory_visible_columns_json = json.dumps(
                inventory_visible_columns
            )

            low_filament_threshold = normalize_low_filament_threshold(
                settings.get("low_filament_threshold")
            )

            primary_profile_data = (
                primary_profile_selection_data()
            )

            primary_profile_data_json = json.dumps(
                primary_profile_data
            )

            orca_filament_options = (
                orca_filament_directory_options()
            )

            orca_filament_options_json = json.dumps(
                orca_filament_options
            )

            saved_orca_filament_dir = str(
                settings.get(
                    "orca_filament_dir",
                    ""
                )
                or ""
            ).strip()

            active_orca_filament_dir = (
                active_orca_filament_directory()
            )

            displayed_orca_filament_dir = (
                saved_orca_filament_dir
                if saved_orca_filament_dir
                else (
                    str(
                        active_orca_filament_dir
                    )
                    if active_orca_filament_dir is not None
                    else ""
                )
            )

            displayed_orca_filament_dir_json = json.dumps(
                displayed_orca_filament_dir
            )

            active_orca_filament_dir_json = json.dumps(
                (
                    str(
                        active_orca_filament_dir
                    )
                    if active_orca_filament_dir is not None
                    else ""
                )
            )

            orca_filament_resolution_status = str(
                LIVE_FILAMENT_DIR_RESULT.get(
                    "status",
                    "unknown"
                )
            )

            orca_filament_resolution_status_json = json.dumps(
                orca_filament_resolution_status
            )

            orca_filament_resolution_message = str(
                LIVE_FILAMENT_DIR_RESULT.get(
                    "message",
                    ""
                )
                or ""
            )

            orca_filament_resolution_message_json = json.dumps(
                orca_filament_resolution_message
            )

            return f"""
<!DOCTYPE html>
<html>

<head>

<style>

:root {{
    --theme-bg:#202124;
    --theme-panel:#2b2d30;
    --theme-panel-alt:#34373b;
    --theme-surface:#25272a;
    --theme-input:#1f2124;
    --theme-border:#555a60;
    --theme-text:#f1f3f4;
    --theme-muted:#b6c8c6;
    --theme-accent:#00a99d;
    --theme-accent-hover:#18bdb2;
    --theme-secondary:#42545c;
    --theme-row:#292c30;
}}
body[data-theme="midnight"] {{
    --theme-bg:#0d1b2a; --theme-panel:#15283d; --theme-panel-alt:#1d3557;
    --theme-surface:#10243a; --theme-input:#0b1826; --theme-border:#46617d;
    --theme-text:#ffffff; --theme-muted:#90e0ef; --theme-accent:#0077b6;
    --theme-accent-hover:#0096c7; --theme-secondary:#1d3557; --theme-row:#132b43;
}}
body[data-theme="graphite"] {{
    --theme-bg:#17191c; --theme-panel:#25282d; --theme-panel-alt:#30343a;
    --theme-surface:#202328; --theme-input:#191b1f; --theme-border:#59616c;
    --theme-text:#f4f4f4; --theme-muted:#c0c6cc; --theme-accent:#6f86a6;
    --theme-accent-hover:#879cba; --theme-secondary:#444b55; --theme-row:#292d33;
}}
body[data-theme="light"] {{
    --theme-bg:#f2f3f5; --theme-panel:#ffffff; --theme-panel-alt:#e5e8eb;
    --theme-surface:#f8f9fa; --theme-input:#ffffff; --theme-border:#a9b0b7;
    --theme-text:#1f2328; --theme-muted:#315f62; --theme-accent:#008f87;
    --theme-accent-hover:#00776f; --theme-secondary:#607884; --theme-row:#f4f6f8;
}}
html {{
    min-height:100%;
    background:var(--theme-bg, #0d1b2a) !important;
}}
body {{
    min-height:100vh;
    box-sizing:border-box;
    background:var(--theme-bg) !important;
    color:var(--theme-text) !important;
}}
.settings-section, .settings-advanced, .update-target-panel, .queue-panel,
.inventory-refresh-status, .maintenance-report-panel {{
    background:var(--theme-panel) !important;
    border-color:var(--theme-border) !important;
    color:var(--theme-text) !important;
}}
.settings-advanced summary, table th, .update-target-details, .inventory-view-controls {{
    background:var(--theme-panel-alt) !important;
    border-color:var(--theme-border) !important;
    color:var(--theme-text) !important;
}}
.maintenance-action-group, .diagnostic-export-panel, .selective-update-panel,
.import-preview-panel, .import-preview-item {{
    background:var(--theme-surface) !important;
    border-color:var(--theme-border) !important;
    color:var(--theme-text) !important;
}}
input, select, textarea, pre {{
    background:var(--theme-input) !important;
    border-color:var(--theme-border) !important;
    color:var(--theme-text) !important;
}}
table td {{ border-color:var(--theme-border) !important; color:var(--theme-text) !important; }}
table tbody tr {{ background:var(--theme-row); }}
table tbody tr:hover {{ background:var(--theme-panel-alt) !important; }}
h1, h2, h3, h4, label, strong, .maintenance-action-buttons button, .help-action {{ color:var(--theme-text) !important; }}
.settings-section-description, .update-target-description, .maintenance-action-group-title,
.diagnostic-export-note, .plugin-version, .inventory-view-count {{ color:var(--theme-muted) !important; }}
button, .help-action {{ background:var(--theme-accent); color:#ffffff; }}
button:hover, .help-action:hover {{ background:var(--theme-accent-hover); }}
.help-action.secondary, .settings-button, .back-button {{ background:var(--theme-secondary); }}

.diagnostic-export-panel {{
    margin:10px 0;
    padding:10px;
    color:#ffffff;
    background:#10243a;
    border:1px solid #46617d;
    border-radius:6px;
}}
.diagnostic-export-panel label {{
    display:inline-flex;
    align-items:center;
    gap:6px;
    color:#ffffff !important;
}}
.spoolman-field-discovery {{ margin-top:12px; padding:12px; background:#102238; border:1px solid #46617d; border-radius:6px; }}
.spoolman-field-discovery-summary {{ margin-bottom:10px; color:#d8efff; }}
.spoolman-field-discovery table {{ margin-top:8px; }}
.spoolman-field-recognized {{ color:#78f0a2; font-weight:bold; }}
body[data-theme="light"] .spoolman-field-discovery {{ background:#f4f6f8; color:#17212b; border-color:#aeb8c2; }}
body[data-theme="light"] .spoolman-field-discovery-summary {{ color:#315f62; }}
body[data-theme="light"] .spoolman-field-recognized {{ color:#176b35; }}

.diagnostic-export-note {{
    margin:6px 0 10px 0;
    color:#90e0ef;
    font-size:12px;
}}
.diagnostic-export-button {{
    background:#1d6f42;
    color:#ffffff;
    font-weight:bold;
}}

.maintenance-report-panel {{
    display:none;
    margin:18px 0;
    padding:14px;
    background:#0d1b2a;
    border:1px solid #48cae4;
    border-radius:6px;
}}

.maintenance-report-panel.visible {{
    display:block;
}}

.maintenance-report-header {{
    display:flex;
    align-items:center;
    justify-content:space-between;
    gap:12px;
    margin-bottom:10px;
}}

.maintenance-report-header h4 {{
    margin:0;
    color:#ffffff !important;
}}

.maintenance-report-actions {{
    display:flex;
    gap:8px;
    flex-wrap:wrap;
}}

.maintenance-report-copy {{
    background:#0077b6;
    color:#ffffff;
}}

.maintenance-report-close {{
    background:#444b55;
    color:#ffffff;
}}

.maintenance-report-status {{
    display:none;
    margin-bottom:8px;
    padding:7px 9px;
    color:#d8ffe4;
    background:#1d6f42;
    border:1px solid #45c978;
    border-radius:4px;
}}

.maintenance-report-status.visible {{
    display:block;
}}

.maintenance-report-status.diagnostic-healthy {{
    color:#d8ffe4;
    background:#1d6f42;
    border-color:#45c978;
}}

.maintenance-report-status.diagnostic-attention {{
    color:#fff1bf;
    background:#765b18;
    border-color:#e0b63f;
}}

.maintenance-report-status.diagnostic-configuration {{
    color:#ffe1e1;
    background:#7a2525;
    border-color:#ff6b6b;
}}

.maintenance-report-output {{
    max-height:420px;
    overflow:auto;
    padding:12px;
    color:#ffffff;
    background:#07111c;
    border:1px solid #334b61;
    border-radius:4px;
    font-family:Consolas,Monaco,monospace;
    font-size:13px;
    line-height:1.45;
    white-space:pre-wrap;
    overflow-wrap:anywhere;
    user-select:text;
    cursor:text;
}}

.update-target-panel {{
    margin:20px 0;
    padding:15px;
    background:#15283d;
    border:1px solid #48cae4;
    border-radius:6px;
}}

.update-target-panel h3,
.update-target-panel h4 {{
    color:#ffffff !important;
}}

.update-target-panel h3 {{
    margin-top:0;
    margin-bottom:8px;
}}

.managed-profile-header {{ display:block; margin-bottom:14px; }}
.managed-profile-header h3 {{ margin:0 0 6px; }}
.managed-profile-intro {{ margin:0 0 7px; max-width:1100px; line-height:1.45; }}
.managed-profile-note {{ margin:8px 0; padding:9px 11px; border-left:3px solid #3794b5; background:rgba(55,148,181,.09); line-height:1.4; }}
.managed-profile-step {{ margin:14px 0; padding:14px; border:1px solid var(--theme-border); border-radius:7px; background:var(--theme-surface); }}
.managed-profile-step-heading {{ display:flex; gap:10px; align-items:flex-start; margin-bottom:12px; }}
.managed-profile-step-heading h4 {{ margin:0 0 4px; font-size:15px; }}
.managed-profile-step-heading p {{ margin:0; line-height:1.4; }}
.managed-profile-step-number {{ display:none; }}
.managed-profile-optional > summary {{
    cursor:pointer;
    display:grid;
    grid-template-columns:16px minmax(0,1fr);
    gap:3px 6px;
    align-items:start;
    list-style:none;
}}
.managed-profile-optional > summary::-webkit-details-marker {{ display:none; }}
.managed-profile-optional > summary::before {{
    content:"▶";
    grid-row:1 / span 2;
    color:var(--theme-accent);
    font-size:12px;
    line-height:1.45;
    transition:transform .15s ease;
}}
.managed-profile-optional[open] > summary::before {{ transform:rotate(90deg); }}
.managed-profile-optional > summary span {{ color:var(--theme-muted); font-size:12px; font-weight:normal; }}
.managed-profile-optional-content {{ margin-top:12px; }}
.settings-destination-highlight {{ animation:settingsDestinationPulse 1.8s ease-out; }}
@keyframes settingsDestinationPulse {{ 0% {{ box-shadow:0 0 0 4px rgba(0,191,196,.65); }} 100% {{ box-shadow:none; }} }}
.inventory-status-action {{ display:block; margin-top:4px; color:var(--theme-accent); font-size:11px; text-decoration:underline; cursor:pointer; }}

.managed-profile-primary-actions {{ display:flex; flex-wrap:wrap; gap:8px; }}
.managed-profile-primary-action {{ background:#008f95 !important; font-weight:bold; }}
.managed-profile-links-heading {{ margin-top:18px; }}
.managed-profile-operation-label {{ display:flex; flex-direction:column; gap:3px; margin:12px 0 8px; }}
.managed-profile-operation-label span {{ font-size:12px; opacity:.85; }}
.managed-field-groups {{ display:grid; grid-template-columns:repeat(2,minmax(280px,1fr)); gap:10px; }}
.managed-field-group {{ margin:0; padding:10px; border:1px solid var(--theme-border); border-radius:6px; }}
.managed-field-group legend {{ padding:0 6px; font-weight:bold; }}
.managed-field-group label {{ display:inline-flex; align-items:center; margin:4px 12px 4px 0; }}
.managed-profile-list-heading {{ display:flex; flex-direction:column; gap:3px; margin:14px 0 8px; }}
@media (max-width:800px) {{ .managed-field-groups {{ grid-template-columns:1fr; }} .managed-profile-primary-actions button {{ width:100%; }} }}
body[data-theme="light"] .managed-profile-note {{ color:#234b53; background:#edf7f8; }}
.bulk-maintenance-toolbar {{ display:flex; flex-wrap:wrap; gap:8px; margin:10px 0; }}
.bulk-maintenance-toolbar button {{ margin:0; }}
#bulk-maintenance-selection-summary {{ margin-bottom:10px; }}
.selective-update-panel {{
    margin:12px 0;
    padding:12px;
    color:#ffffff;
    background:#10243a;
    border:1px solid #5c7fa3;
    border-radius:6px;
}}
.selective-update-panel strong {{
    color:#ffffff !important;
    font-size:14px;
}}
.selective-update-panel .update-target-description {{
    color:#90e0ef !important;
}}
.selective-update-fields {{
    display:flex;
    flex-wrap:wrap;
    gap:9px 16px;
    margin:10px 0 12px 0;
}}
.selective-update-fields label {{
    display:inline-flex;
    align-items:center;
    gap:6px;
    color:#ffffff !important;
    font-weight:600;
    opacity:1 !important;
}}
.selective-update-fields input[type=checkbox] {{
    width:auto;
    margin:0;
    accent-color:#00b4d8;
}}
.selective-update-button {{
    background:#9a6700;
    color:#ffffff;
    font-weight:bold;
}}

.indexed-profile-header {{
    display:flex;
    align-items:center;
    justify-content:space-between;
    gap:12px;
    margin-bottom:8px;
}}

.indexed-profile-header h3 {{
    margin:0;
}}

.refresh-indexed-profiles {{
    flex:0 0 auto;
    margin:0;
    background:#0077b6;
    color:#ffffff;
    font-weight:bold;
    white-space:nowrap;
}}

.refresh-indexed-profiles:hover {{
    background:#0096c7;
}}

.refresh-indexed-profiles:disabled {{
    opacity:0.55;
    cursor:not-allowed;
}}

@media (max-width:700px) {{
    .indexed-profile-header {{
        align-items:stretch;
        flex-direction:column;
    }}

    .refresh-indexed-profiles {{
        width:100%;
    }}
}}

.update-target-description {{
    color:#90e0ef;
    margin:6px 0;
}}

.indexed-profile-summary {{
    display:grid;
    grid-template-columns:
        repeat(
            auto-fit,
            minmax(120px, 1fr)
        );
    gap:8px;
    margin:12px 0;
}}

.indexed-profile-summary-item {{
    padding:9px 10px;
    color:#ffffff;
    background:#0d1b2a;
    border:1px solid #46617d;
    border-radius:5px;
    cursor:pointer;
    user-select:none;
    transition:
        border-color 0.15s ease,
        box-shadow 0.15s ease,
        transform 0.15s ease;
}}

.indexed-profile-summary-item:hover {{
    border-color:#48cae4;
    transform:translateY(-1px);
}}

.indexed-profile-summary-item:focus {{
    border-color:#48cae4;
    outline:none;
    box-shadow:0 0 0 2px rgba(72,202,228,0.4);
}}

.indexed-profile-summary-item.active {{
    border-color:#ffffff;
    box-shadow:0 0 0 2px #48cae4;
}}

.indexed-profile-summary-label {{
    display:block;
    color:#90e0ef;
    font-size:11px;
    font-weight:bold;
    text-transform:uppercase;
}}

.indexed-profile-summary-value {{
    display:block;
    margin-top:3px;
    color:#ffffff;
    font-size:20px;
    font-weight:bold;
}}

.indexed-profile-summary-item.missing {{
    border-color:#ff6b6b;
    background:#4a2028;
}}

.indexed-profile-summary-item.moved {{
    border-color:#e0b63f;
    background:#4f421d;
}}

.indexed-profile-summary-item.warning {{
    border-color:#e0b63f;
    background:#443a1c;
}}

.indexed-profile-summary-item.missing.active {{
    border-color:#ffffff;
    box-shadow:0 0 0 2px #ff6b6b;
}}

.indexed-profile-summary-item.moved.active,
.indexed-profile-summary-item.warning.active {{
    border-color:#ffffff;
    box-shadow:0 0 0 2px #e0b63f;
}}

.indexed-profile-filter-row {{
    display:flex;
    align-items:center;
    gap:10px;
    margin:12px 0;
    flex-wrap:wrap;
}}

.indexed-profile-filter-row label {{
    color:#ffffff;
    font-weight:bold;
}}

.indexed-profile-filter {{
    box-sizing:border-box;
    min-width:220px;
    padding:8px;
    color:#ffffff;
    background:#0d1b2a;
    border:1px solid #46617d;
    border-radius:4px;
}}

.indexed-profile-filter:focus {{
    border-color:#48cae4;
    outline:none;
}}

.indexed-profile-reset {{
    margin:0;
    background:#444b55;
    color:#ffffff;
    font-weight:bold;
    white-space:nowrap;
}}

.indexed-profile-reset:hover {{
    background:#59616c;
}}

.indexed-profile-legend {{
    display:flex;
    align-items:center;
    gap:8px 14px;
    margin:10px 0 14px 0;
    padding:9px 10px;
    color:#ffffff;
    background:#0d1b2a;
    border:1px solid #46617d;
    border-radius:5px;
    flex-wrap:wrap;
}}

.indexed-profile-legend-title {{
    color:#ffffff;
    font-weight:bold;
}}

.indexed-profile-legend-item {{
    display:inline-flex;
    align-items:center;
    gap:6px;
    color:#cfe8ff;
    font-size:12px;
}}

.indexed-profile-legend-marker {{
    width:10px;
    height:10px;
    flex:0 0 10px;
    border-radius:50%;
}}

.indexed-profile-legend-marker.current {{
    background:#45c978;
    border:1px solid #d8ffe4;
}}

.indexed-profile-legend-marker.missing {{
    background:#ff6b6b;
    border:1px solid #ffe1e1;
}}

.indexed-profile-legend-marker.moved {{
    background:#e0b63f;
    border:1px solid #fff1bf;
}}

.indexed-profile-legend-marker.warning {{
    background:#d98e35;
    border:1px solid #ffe0b2;
}}

@media (max-width:700px) {{
    .indexed-profile-filter-row {{
        align-items:stretch;
        flex-direction:column;
    }}

    .indexed-profile-filter {{
        width:100%;
    }}

    .indexed-profile-reset {{
        width:100%;
    }}
}}

.update-target-layout {{
    display:flex;
    gap:15px;
    align-items:stretch;
    margin-top:15px;
}}

.update-target-spool-list {{
    flex:0 0 220px;
    min-width:180px;
    max-height:320px;
    overflow-y:auto;
    padding:8px;
    background:#0d1b2a;
    border:1px solid #46617d;
    border-radius:5px;
}}

.update-target-spool-button {{
    display:block;
    width:100%;
    margin:0 0 6px 0;
    padding:9px 10px;
    text-align:left;
    color:#ffffff;
    background:#1d3557;
    border:1px solid transparent;
    border-radius:4px;
    cursor:pointer;
}}

.update-target-spool-button:hover {{
    border-color:#48cae4;
}}

.update-target-spool-button.active {{
    background:#0077b6;
    border-color:#90e0ef;
}}

.update-target-spool-button.has-missing {{
    background:#5c2020;
    border-color:#ff6b6b;
}}

.update-target-spool-button.has-missing:hover {{
    background:#702828;
    border-color:#ff8a8a;
}}

.update-target-spool-button.has-missing.active {{
    background:#7a2525;
    border-color:#ffffff;
    box-shadow:0 0 0 2px #ff6b6b;
}}

.update-target-spool-button.has-moved {{
    background:#594b20;
    border-color:#e0b63f;
}}

.update-target-spool-button.has-moved:hover {{
    background:#6b5a26;
    border-color:#ffd45f;
}}

.update-target-spool-button.has-moved.active {{
    background:#765b18;
    border-color:#ffffff;
    box-shadow:0 0 0 2px #e0b63f;
}}

.update-target-spool-relink {{
    display:inline-block;
    margin-top:4px;
    padding:2px 6px;
    color:#fff1bf;
    background:#765b18;
    border:1px solid #e0b63f;
    border-radius:10px;
    font-size:11px;
    font-weight:bold;
}}

.update-target-spool-warning {{
    display:inline-block;
    margin-top:4px;
    padding:2px 6px;
    color:#ffe1e1;
    background:#7a2525;
    border:1px solid #ff6b6b;
    border-radius:10px;
    font-size:11px;
    font-weight:bold;
}}

.update-target-spool-name {{
    display:block;
    font-weight:bold;
}}

.update-target-spool-status {{
    display:block;
    margin-top:3px;
    color:#cfe8ff;
    font-size:12px;
}}

.update-target-details {{
    flex:1;
    min-width:0;
    padding:12px;
    background:#1d3557;
    border:1px solid #46617d;
    border-radius:5px;
}}

.update-target-details h4 {{
    margin-top:0;
    margin-bottom:8px;
}}

.update-target-status {{
    margin-bottom:12px;
    color:#90e0ef;
    font-size:13px;
}}

.update-target-profile-list {{
    margin:8px 0 14px 0;
}}

.update-target-profile-option {{
    display:flex;
    align-items:flex-start;
    gap:8px;
    margin:7px 0;
    padding:8px;
    background:#15283d;
    border:1px solid #46617d;
    border-radius:4px;
}}

.update-target-profile-option.current {{
    border-color:#45c978;
}}

.update-target-profile-option.missing {{
    border-color:#ff6b6b;
    background:#4a2028;
}}

.update-target-profile-option.moved {{
    border-color:#e0b63f;
    background:#4f421d;
}}

.update-target-profile-status {{
    display:inline-block;
    margin-top:5px;
    padding:2px 6px;
    border-radius:10px;
    font-size:11px;
    font-weight:bold;
}}

.update-target-profile-status.current {{
    color:#d8ffe4;
    background:#1d6f42;
    border:1px solid #45c978;
}}

.update-target-profile-status.missing {{
    color:#ffe1e1;
    background:#7a2525;
    border:1px solid #ff6b6b;
}}

.update-target-profile-status.moved {{
    color:#fff1bf;
    background:#765b18;
    border:1px solid #e0b63f;
}}

.remove-missing-index-entry {{
    flex:0 0 auto;
    align-self:center;
    margin:0;
    background:#8b2e2e;
    color:#ffffff;
    font-weight:bold;
}}

.remove-missing-index-entry:hover {{
    background:#b23a3a;
}}

.remove-missing-index-entry:disabled {{
    opacity:0.5;
    cursor:not-allowed;
}}

.relink-moved-index-entry {{
    flex:0 0 auto;
    align-self:center;
    margin:0;
    background:#8a6d16;
    color:#ffffff;
    font-weight:bold;
}}

.relink-moved-index-entry:hover {{
    background:#aa861c;
}}

.relink-moved-index-entry:disabled {{
    opacity:0.5;
    cursor:not-allowed;
}}

.update-target-replacement-file {{
    display:block;
    margin-top:5px;
    color:#fff1bf;
    font-size:12px;
    overflow-wrap:anywhere;
}}

.update-target-profile-label {{
    flex:1;
    min-width:0;
}}

.update-target-profile-name {{
    display:block;
    color:#ffffff;
    font-weight:bold;
    overflow-wrap:anywhere;
}}

.update-target-profile-file {{
    display:block;
    margin-top:3px;
    color:#90e0ef;
    font-size:12px;
    overflow-wrap:anywhere;
}}

.update-target-current-marker {{
    display:inline-block;
    margin-top:4px;
    padding:2px 6px;
    color:#d8ffe4;
    background:#1d6f42;
    border:1px solid #45c978;
    border-radius:10px;
    font-size:11px;
    font-weight:bold;
}}

.update-target-action {{
    background:#0077b6;
    color:#ffffff;
    font-weight:bold;
}}

.update-target-action:disabled {{
    opacity:0.5;
    cursor:not-allowed;
}}

.update-target-empty {{
    padding:12px;
    color:#90e0ef;
    font-style:italic;
}}

@media (max-width:800px) {{
    .update-target-layout {{
        flex-direction:column;
    }}

    .update-target-spool-list {{
        flex-basis:auto;
        max-height:180px;
    }}
}}

.profile-status {{
    display:inline-block;
    padding:4px 8px;
    border-radius:12px;
    font-weight:bold;
    font-size:12px;
    white-space:nowrap;
}}

.profile-current {{
    color:#d8ffe4;
    background:#1d6f42;
    border:1px solid #45c978;
}}

.profile-legacy {{
    color:#d8efff;
    background:#22577a;
    border:1px solid #48cae4;
}}

.profile-multiple {{
    color:#d8efff;
    background:#22577a;
    border:1px solid #48cae4;
}}

.profile-multiple-warning {{
    color:#fff1bf;
    background:#765b18;
    border:1px solid #e0b63f;
}}

.profile-not-imported {{
    color:#e6e6e6;
    background:#444b55;
    border:1px solid #747c87;
}}

.profile-warning {{
    color:#fff1bf;
    background:#765b18;
    border:1px solid #e0b63f;
}}

.profile-error {{
    color:#ffe1e1;
    background:#7a2525;
    border:1px solid #ff6b6b;
}}

.inventory-view-controls {{
    display:grid;
    grid-template-columns:minmax(180px,2fr) repeat(4,minmax(120px,1fr)) auto;
    gap:8px;
    align-items:end;
    margin:14px 0 8px 0;
    padding:10px;
    background:#10243a;
    border:1px solid #46617d;
    border-radius:6px;
}}
.inventory-view-control label {{
    display:block;
    margin-bottom:4px;
    color:#90e0ef;
    font-size:11px;
    font-weight:bold;
    text-transform:uppercase;
}}
.inventory-view-control input,
.inventory-view-control select {{
    width:100%;
    box-sizing:border-box;
    margin:0;
    padding:8px;
    color:#ffffff;
    background:#0d1b2a;
    border:1px solid #46617d;
    border-radius:4px;
}}
.inventory-view-reset {{
    margin:0;
    background:#444b55;
    color:#ffffff;
    white-space:nowrap;
}}
.inventory-view-count {{
    margin:0 0 12px 0;
    color:#cfe8ff;
    font-size:12px;
}}
.inventory-column-settings {{
    display:flex;
    flex-wrap:wrap;
    gap:8px 14px;
    margin-top:8px;
}}
.inventory-column-settings label {{
    display:inline-flex;
    align-items:center;
    gap:5px;
    margin:0;
}}
.inventory-column-settings input {{ width:auto; margin:0; }}
.inventory-low-row {{ background:#4f421d !important; }}
.inventory-low-badge {{
    display:inline-block;
    margin-left:6px;
    padding:2px 6px;
    color:#fff1bf;
    background:#765b18;
    border:1px solid #e0b63f;
    border-radius:10px;
    font-size:11px;
    font-weight:bold;
}}
.inventory-spool-link {{ color:#90e0ef; font-weight:bold; text-decoration:underline; }}
.inventory-low-summary {{ color:#fff1bf; font-weight:bold; }}
.inventory-empty-row td {{
    padding:18px;
    color:#cfe8ff;
    text-align:center;
}}
@media (max-width:900px) {{
    .inventory-view-controls {{
        grid-template-columns:repeat(2,minmax(150px,1fr));
    }}
}}
@media (max-width:560px) {{
    .inventory-view-controls {{
        grid-template-columns:1fr;
    }}
    .inventory-view-reset {{
        width:100%;
    }}
}}
.inventory-refresh-status {{ display:grid; grid-template-columns:repeat(4,minmax(130px,1fr)); gap:8px; margin:14px 0; }}
.inventory-table-actions {{ display:flex; align-items:center; flex-wrap:wrap; gap:8px; margin:12px 0 8px; }}
.inventory-table-actions label {{ display:inline-flex; align-items:center; gap:6px; margin:0 0 0 7px !important; }}
.inventory-table-actions input {{ margin:0; }}
.inventory-refresh-status-item {{ padding:9px 10px; color:#ffffff; background:#15283d; border:1px solid #46617d; border-radius:5px; }}
.inventory-refresh-status-label {{ display:block; color:#90e0ef; font-size:11px; font-weight:bold; text-transform:uppercase; }}
.inventory-refresh-status-value {{ display:block; margin-top:3px; color:#ffffff; font-size:13px; font-weight:bold; overflow-wrap:anywhere; }}
.inventory-refresh-status-item.loading {{ border-color:#e0b63f; background:#4f421d; }}
.inventory-refresh-status-item.success {{ border-color:#45c978; background:#1d4f37; }}
.inventory-refresh-status-item.failure {{ border-color:#ff6b6b; background:#4a2028; }}
@media (max-width:800px) {{ .inventory-refresh-status {{ grid-template-columns:repeat(2,minmax(130px,1fr)); }} }}
@media (max-width:500px) {{ .inventory-refresh-status {{ grid-template-columns:1fr; }} }}
.inventory-recovery-panel {{ display:none; margin:0 0 16px 0; padding:14px; color:#ffe1e1; background:#4a2028; border:1px solid #ff6b6b; border-radius:6px; }}
.inventory-recovery-panel.visible {{ display:block; }}
.inventory-recovery-panel h3 {{ margin:0 0 8px 0; color:#ffffff !important; }}
.inventory-recovery-message {{ margin:0 0 10px 0; white-space:pre-wrap; overflow-wrap:anywhere; }}
.inventory-recovery-details {{ margin:0 0 12px 0; color:#ffd7d7; font-size:12px; line-height:1.45; overflow-wrap:anywhere; }}
.inventory-recovery-log {{ display:none; margin:6px 0 12px 0; color:#ffd7d7; }}
.inventory-recovery-log.visible {{ display:block; }}
.inventory-recovery-actions {{ display:flex; gap:8px; flex-wrap:wrap; }}
.inventory-retry-button {{ margin:0; background:#0077b6; color:#ffffff; font-weight:bold; }}
.inventory-retry-button:disabled {{ opacity:0.55; cursor:not-allowed; }}
.inventory-settings-button {{ margin:0; background:#1d3557; color:#ffffff; font-weight:bold; }}
.page-header {{
    display:flex;
    align-items:center;
    justify-content:space-between;
    gap:15px;
    margin-bottom:15px;
}}

.page-header h1 {{
    margin:0;
}}

.settings-button {{
    background:#1d3557;
    color:#ffffff;
    font-weight:bold;
    white-space:nowrap;
}}

.back-button {{
    background:#1d3557;
    color:#ffffff;
    font-weight:bold;
    margin-bottom:20px;
}}

.settings-sticky-header {{
    position:sticky;
    top:0;
    z-index:100;
    display:flex;
    align-items:center;
    justify-content:space-between;
    gap:14px;
    margin:-20px -20px 20px -20px;
    padding:12px 20px;
    background:#0d1b2a;
    border-bottom:2px solid #48cae4;
    box-shadow:0 4px 12px rgba(0,0,0,0.35);
}}

.settings-header-left,
.settings-header-right {{
    display:flex;
    align-items:center;
    gap:10px;
}}

.settings-header-title {{
    margin:0;
    color:#ffffff !important;
    font-size:22px;
}}

.settings-content {{
    display:flex;
    flex-direction:column;
    gap:18px;
}}
.settings-quick-preferences {{ border-color:#48cae4; }}
.settings-preference-grid {{ display:grid; grid-template-columns:repeat(2,minmax(0,1fr)); gap:14px; }}
.settings-preference-group {{ padding:12px; background:rgba(0,0,0,0.12); border:1px solid #46617d; border-radius:6px; }}
.settings-preference-grid + .settings-preference-group {{ margin-top:14px; }}
.settings-preference-group + .settings-preference-group {{ margin-top:14px; }}
.settings-preference-grid .settings-preference-group + .settings-preference-group {{ margin-top:0; }}
.settings-preference-group h4 {{ margin:0 0 12px; color:#ffffff; }}
.settings-preference-group .settings-field:last-child {{ margin-bottom:0; }}
.settings-preference-columns .settings-field {{ margin-bottom:0; }}
@media (max-width:760px) {{
    .settings-preference-grid {{ grid-template-columns:1fr; }}
    .settings-preference-grid .settings-preference-group + .settings-preference-group {{ margin-top:14px; }}
}}
body[data-theme="light"] .settings-preference-group {{ background:#f4f6f8; border-color:#aeb8c2; }}
body[data-theme="light"] .settings-preference-group h4,
body[data-theme="light"] .settings-preference-columns .settings-field-label {{ color:#17212b !important; }}

.settings-update-section .settings-preference-grid {{ align-items:end; }}
.settings-update-section .maintenance-action-buttons {{ margin-top:12px; }}
.settings-update-section .update-auto-check-field {{
    display:flex;
    width:fit-content;
    margin-top:10px;
    align-items:center;
    gap:6px;
}}
.update-check-result {{ max-height:260px; overflow:auto; line-height:1.35; }}
.settings-help-section {{ margin-top:0; }}
.settings-help-section h3 {{ margin-top:0; }}
.update-check-result {{ margin-top:12px; padding:10px; white-space:pre-wrap; overflow-wrap:anywhere; color:var(--theme-text) !important; background:var(--theme-surface); border:1px solid var(--theme-border); border-radius:6px; }}
.update-check-result.available {{ color:#d8ffe4 !important; border-color:#45c978; background:#1d4f37; }}
.update-check-result.failure {{ color:#ffe1e1 !important; border-color:#ff6b6b; background:#4a2028; }}
body[data-theme="light"] .update-check-result {{ color:#17212b !important; background:#f4f6f8; }}
body[data-theme="light"] .update-check-result.available {{ color:#174b2a !important; background:#e5f5e9; border-color:#4f9b65; }}
body[data-theme="light"] .update-check-result.failure {{ color:#671717 !important; background:#ffe8e8; border-color:#c65b5b; }}
.field-mapping-grid {{ display:grid; grid-template-columns:repeat(2,minmax(280px,1fr)); gap:10px 14px; margin:12px 0; }}
.field-mapping-row {{ display:grid; grid-template-columns:minmax(150px,0.8fr) minmax(210px,1.2fr); gap:8px; align-items:center; }}
.field-mapping-row span {{ font-weight:bold; }}
.field-mapping-row input {{ width:100%; box-sizing:border-box; }}
@media (max-width:880px) {{ .field-mapping-grid {{ grid-template-columns:1fr; }} }}
body[data-theme="light"] .field-mapping-row span {{ color:#17212b !important; }}

.settings-section {{
    padding:16px;
    background:#15283d;
    border:1px solid #46617d;
    border-radius:7px;
}}

.settings-section h3 {{
    margin:0 0 12px 0;
    color:#ffffff !important;
}}

.settings-section-description {{
    margin:0 0 14px 0;
    color:#90e0ef;
}}

.settings-field {{
    margin-bottom:16px;
}}

.spoolman-connection-actions {{
    display:flex;
    align-items:center;
    gap:10px;
    margin-top:10px;
    flex-wrap:wrap;
}}

.spoolman-connection-test {{
    margin:0;
    background:#0077b6;
    color:#ffffff;
    font-weight:bold;
}}

.spoolman-connection-test:hover {{
    background:#0096c7;
}}

.spoolman-connection-test:disabled {{
    opacity:0.55;
    cursor:not-allowed;
}}

.spoolman-connection-note {{
    color:#90e0ef;
    font-size:12px;
}}

.spoolman-connection-result {{
    display:inline-flex;
    align-items:center;
    gap:6px;
    padding:5px 9px;
    color:#d8efff;
    background:#22577a;
    border:1px solid #48cae4;
    border-radius:12px;
    font-size:12px;
    font-weight:bold;
    white-space:nowrap;
}}

.spoolman-connection-result.success {{
    color:#d8ffe4;
    background:#1d6f42;
    border-color:#45c978;
}}

.spoolman-connection-result.failure {{
    color:#ffe1e1;
    background:#7a2525;
    border-color:#ff6b6b;
}}

.spoolman-connection-result.testing {{
    color:#fff1bf;
    background:#765b18;
    border-color:#e0b63f;
}}

.spoolman-connection-result-dot {{
    width:8px;
    height:8px;
    flex:0 0 8px;
    background:currentColor;
    border-radius:50%;
}}

@media (max-width:700px) {{
    .spoolman-connection-actions {{
        align-items:stretch;
        flex-direction:column;
    }}

    .spoolman-connection-test {{
        width:100%;
    }}
}}

.settings-field:last-child {{
    margin-bottom:0;
}}

.settings-field label,
.settings-field-label {{
    display:block;
    margin-bottom:6px;
    color:#ffffff;
    font-weight:bold;
}}

.settings-field input[type="text"],
.settings-field select {{
    display:block;
    box-sizing:border-box;
    width:100%;
    padding:8px;
    color:#ffffff;
    background:#0d1b2a;
    border:1px solid #46617d;
    border-radius:4px;
}}

.settings-field input[type="text"]:focus,
.settings-field select:focus {{
    border-color:#48cae4;
    outline:none;
}}

.orca-folder-controls {{
    display:grid;
    grid-template-columns:minmax(220px, 1fr) auto;
    gap:8px;
    align-items:end;
}}

.orca-folder-select {{
    box-sizing:border-box;
    width:100%;
    padding:8px;
    color:#ffffff;
    background:#0d1b2a;
    border:1px solid #46617d;
    border-radius:4px;
}}

.orca-folder-select:focus {{
    border-color:#48cae4;
    outline:none;
}}

.orca-folder-use-button {{
    margin:0;
    white-space:nowrap;
    background:#0077b6;
    color:#ffffff;
}}

.orca-folder-use-button:hover {{
    background:#0096c7;
}}

.orca-folder-details {{
    margin-top:8px;
    padding:9px;
    color:#90e0ef;
    background:#0d1b2a;
    border:1px solid #46617d;
    border-radius:4px;
    font-size:13px;
    line-height:1.4;
    white-space:pre-wrap;
    overflow-wrap:anywhere;
}}

.orca-folder-validation {{
    display:none;
    margin-top:8px;
    padding:8px;
    border-radius:4px;
}}

.orca-folder-validation.visible {{
    display:block;
}}

.orca-folder-validation.valid {{
    color:#d8ffe4;
    background:#1d6f42;
    border:1px solid #45c978;
}}

.orca-folder-validation.invalid {{
    color:#ffe1e1;
    background:#7a2525;
    border:1px solid #ff6b6b;
}}

.orca-folder-active {{
    margin-top:10px;
    padding:8px;
    color:#d8efff;
    background:#22577a;
    border:1px solid #48cae4;
    border-radius:4px;
    font-size:13px;
    line-height:1.4;
    overflow-wrap:anywhere;
}}

.orca-folder-active strong {{
    color:#ffffff;
}}

@media (max-width:700px) {{
    .orca-folder-controls {{
        grid-template-columns:1fr;
    }}

    .orca-folder-use-button {{
        width:100%;
    }}
}}

.settings-checkbox-field {{
    display:flex;
    align-items:flex-start;
    gap:8px;
    margin:10px 0;
    color:#ffffff;
}}

.settings-checkbox-field input {{
    margin-top:3px;
}}

.settings-restart-notice {{
    margin-top:14px;
    padding:9px;
    color:#fff1bf;
    background:#5d4917;
    border:1px solid #e0b63f;
    border-radius:4px;
}}

.settings-advanced {{
    padding:0;
    overflow:hidden;
}}

.settings-advanced summary {{
    padding:14px 16px;
    color:#ffffff;
    background:#1d3557;
    font-size:17px;
    font-weight:bold;
    cursor:pointer;
    user-select:none;
}}

.settings-advanced summary:hover {{
    background:#24466e;
}}

.settings-advanced[open] summary {{
    border-bottom:1px solid #46617d;
}}

.settings-advanced-content {{
    padding:16px;
}}

.help-actions {{
    display:flex;
    flex-wrap:wrap;
    align-items:center;
    gap:8px;
}}
.help-actions .help-action {{
    width:auto;
    min-width:0;
    min-height:0;
    margin:0;
    padding:7px 12px;
    font-size:12px;
    white-space:nowrap;
}}
.maintenance-actions {{
    display:grid;
    gap:8px;
}}
.maintenance-action-group {{
    padding:8px;
    background:#10243a;
    border:1px solid #46617d;
    border-radius:6px;
}}
.maintenance-action-group-title {{
    margin:0 0 6px 0;
    color:#90e0ef;
    font-size:11px;
    font-weight:bold;
    text-transform:uppercase;
}}
.maintenance-action-buttons {{
    display:flex;
    flex-wrap:wrap;
    align-items:center;
    gap:6px;
}}
.maintenance-action-buttons button {{
    width:auto;
    min-width:0;
    min-height:0;
    margin:0;
    padding:7px 10px;
    font-size:12px;
    line-height:1.2;
    white-space:nowrap;
}}
.maintenance-action-group .diagnostic-export-panel {{
    margin:8px 0 0 0;
    padding:8px;
}}
.maintenance-action-group .diagnostic-export-note {{
    margin:4px 0 7px 0;
}}
.maintenance-action-group .diagnostic-export-button {{
    width:auto;
    min-height:0;
    margin:0;
    padding:7px 10px;
    font-size:12px;
}}
@media (max-width:620px) {{
    .help-actions,
    .maintenance-action-buttons {{
        align-items:stretch;
    }}
    .help-actions .help-action,
    .maintenance-action-buttons button {{
        white-space:normal;
    }}
}}

.help-action {{
    display:inline-block;
    padding:10px 12px;
    color:#ffffff;
    background:#0077b6;
    border:none;
    border-radius:4px;
    text-decoration:none;
    cursor:pointer;
}}

.help-action:hover {{
    background:#0096c7;
}}

.help-action.secondary {{
    background:#1d3557;
}}

.plugin-version {{
    margin-top:14px;
    color:#90e0ef;
    font-size:13px;
}}

.settings-save-status {{
    display:inline-flex;
    align-items:center;
    gap:7px;
    padding:5px 9px;
    border:1px solid transparent;
    border-radius:12px;
    font-size:13px;
    font-weight:bold;
    white-space:nowrap;
}}

.settings-save-status.saved {{
    color:#d8ffe4;
    background:#1d6f42;
    border-color:#45c978;
}}

.settings-save-status.unsaved {{
    color:#fff1bf;
    background:#765b18;
    border-color:#e0b63f;
}}

.settings-save-status.saving {{
    color:#d8efff;
    background:#22577a;
    border-color:#48cae4;
}}

.settings-save-status.error {{
    color:#ffe1e1;
    background:#7a2525;
    border-color:#ff6b6b;
}}

.settings-status-dot {{
    width:8px;
    height:8px;
    flex:0 0 8px;
    background:currentColor;
    border-radius:50%;
}}

.settings-top-back {{
    margin:0;
    background:#1d3557;
    color:#ffffff;
    font-weight:bold;
}}

.settings-top-save {{
    margin:0;
    min-width:120px;
    background:#28a745;
    color:#ffffff;
    font-weight:bold;
}}

.settings-top-save:disabled {{
    opacity:0.5;
    cursor:not-allowed;
    background:#444b55;
}}

@media (max-width:700px) {{
    .settings-sticky-header {{
        align-items:flex-start;
        flex-direction:column;
    }}

    .settings-header-left,
    .settings-header-right {{
        width:100%;
        justify-content:space-between;
    }}

    .settings-header-title {{
        font-size:19px;
    }}
}}

.variable-reference {{
    margin:10px 0 20px 0;
    padding:12px;
    color:#ffffff;
    background:#15283d;
    border:1px solid #48cae4;
    border-radius:6px;
}}

.variable-reference code {{
    color:#90e0ef;
    font-weight:bold;
}}

.variable-reference ul {{
    margin:8px 0 0 20px;
    padding:0;
}}

.variable-reference li {{
    margin:5px 0;
}}
















.field-invalid {{
    color:#ff6b6b !important;
    border:2px solid #ff6b6b !important;
    background:#3a1717 !important;
}}

.label-invalid {{
    color:#ff6b6b !important;
    font-weight:bold;
}}

.field-error {{
    display:none;
    margin-top:8px;
    margin-bottom:0;
    color:#ff6b6b;
    font-weight:bold;
    line-height:1.35;
}}

.tab-panel {{
    display:none;
}}

.tab-panel.active {{
    display:block;
}}

.import-layout {{
    display:flex;
    gap:20px;
    align-items:flex-start;
}}

.inventory-panel {{
    flex:3;
}}

.import-preview-panel {{
    display:none;
    margin-top:14px;
    padding:12px;
    background:#10243a;
    border:1px solid #48cae4;
    border-radius:6px;
}}
.import-preview-panel.visible {{ display:block; }}
.import-preview-item {{ margin:10px 0; padding:10px; background:#0d1b2a; border:1px solid #46617d; border-radius:5px; }}
.import-preview-item h4 {{ margin:0 0 6px 0; color:#ffffff !important; }}
.import-preview-meta {{ color:#cfe8ff; font-size:12px; overflow-wrap:anywhere; }}
.import-preview-inheritance {{
    margin:8px 0;
    padding:8px;
    border-left:3px solid var(--theme-accent);
    background:var(--theme-surface);
    color:var(--theme-text);
    white-space:pre-line;
    font-size:12px;
}}
.import-preview-fields {{ width:100%; margin-top:8px; font-size:12px; }}
.import-preview-fields th, .import-preview-fields td {{ padding:5px; text-align:left; }}
.import-preview-changed {{ color:#fff1bf; }}
.import-preview-actions {{ display:flex; gap:12px; align-items:center; flex-wrap:wrap; }}
.import-preview-actions-top {{
    position:sticky;
    top:8px;
    z-index:20;
    justify-content:space-between;
    margin:0 0 12px 0;
    padding:8px 10px;
    background:var(--theme-panel-alt) !important;
    color:var(--theme-text) !important;
    border:1px solid var(--theme-border) !important;
    border-radius:6px;
    box-shadow:0 2px 6px rgba(0,0,0,0.18);
}}
.import-preview-action-note {{
    flex:1 1 180px;
    min-width:0;
    color:var(--theme-muted) !important;
    font-size:12px;
    line-height:1.35;
}}
.import-preview-action-buttons {{
    display:flex;
    flex:0 0 auto;
    gap:8px;
    align-items:center;
}}
.import-preview-action-buttons button {{
    min-width:112px;
    margin:0;
    padding:8px 14px;
    color:#ffffff !important;
}}
.import-preview-execute {{ background:#1d6f42 !important; }}
.import-preview-execute:hover {{ background:#258a52 !important; }}
.import-preview-cancel {{ background:var(--theme-secondary) !important; }}
.import-preview-cancel:hover {{ filter:brightness(1.12); }}
@media (max-width:700px) {{
    .import-preview-actions-top {{ align-items:stretch; }}
    .import-preview-action-note {{ flex-basis:100%; }}
    .import-preview-action-buttons {{ width:100%; }}
    .import-preview-action-buttons button {{ flex:1 1 0; min-width:0; }}
}}

.queue-panel {{
    flex:1;
    min-width:300px;

    background:#1d3557;
    border:2px solid #48cae4;

    border-radius:8px;
    padding:15px;

    color:white;

    box-shadow: 0 0 10px rgba(72,202,228,0.3);
}}

.queue-panel * {{
    color:white;
}}

.queue-panel h3 {{
    margin-top:0;
    color:white;
}}

.confirm-button {{
    background:#28a745;
    color:white;
    font-weight:bold;
    font-size:16px;

    width:100%;
    padding:12px;
    margin-top:10px;
}}

.queue-item {{
    padding:4px 0;
}}

.last-import-panel {{
    display:none;
    margin-top:16px;
    padding-top:14px;
    border-top:1px solid #48cae4;
}}

.last-import-panel.visible {{
    display:block;
}}

.last-import-panel h4 {{
    margin:0 0 10px 0;
    color:#ffffff !important;
}}

.last-import-summary {{
    display:grid;
    grid-template-columns:repeat(2, minmax(0, 1fr));
    gap:6px;
    margin-bottom:12px;
}}

.last-import-summary-item {{
    padding:6px 8px;
    color:#ffffff;
    background:#15283d;
    border:1px solid #46617d;
    border-radius:4px;
}}

.last-import-section {{
    margin-top:10px;
}}

.last-import-section-title {{
    margin-bottom:4px;
    color:#90e0ef;
    font-weight:bold;
}}

.last-import-item {{
    padding:3px 0;
    color:#ffffff;
    overflow-wrap:anywhere;
}}

.last-import-failure {{
    margin:5px 0;
    padding:7px;
    color:#ffe1e1;
    background:#5c2020;
    border:1px solid #ff6b6b;
    border-radius:4px;
}}

.last-import-failure-name {{
    display:block;
    font-weight:bold;
}}

.last-import-failure-reason {{
    display:block;
    margin-top:3px;
    font-size:12px;
}}

.last-import-restart {{
    margin-top:12px;
    padding:8px;
    color:#fff1bf;
    background:#5d4917;
    border:1px solid #e0b63f;
    border-radius:4px;
}}

.last-import-clear {{
    margin-top:12px;
    background:#444b55;
    color:#ffffff;
}}

tr.imported {{
opacity: 0.45;
}}

thead {{
    display: table-header-group;
}}

body {{
    font-family:Segoe UI,Arial;
    margin:0;
    padding:20px;
}}

button {{
    background:#0077b6;
    color:white;
    border:none;
    padding:10px;
    border-radius:4px;
    margin-right:8px;
    cursor:pointer;
}}

#status {{
    margin-top:15px;
    margin-bottom:15px;
}}

.inventory-sort-header {{
    cursor:pointer;
    user-select:none;
    white-space:nowrap;
}}
.inventory-sort-header:hover {{
    background:#274a72;
}}
.inventory-sort-header:focus {{
    outline:2px solid #48cae4;
    outline-offset:-2px;
}}
.inventory-sort-indicator {{
    display:inline-block;
    min-width:12px;
    margin-left:5px;
    color:#90e0ef;
    font-size:11px;
}}

table {{
    width:100%;
    border-collapse:collapse;
}}

table th {{
    background:#1d3557;
    color:white !important;
    opacity:1 !important;
}}

td {{
    padding:8px;
    border-top:1px solid #334;
}}

input[type=text] {{
    width:100%;
}}


body[data-theme="light"] button,
body[data-theme="light"] .help-action,
body[data-theme="light"] .maintenance-action-buttons button {{
    color:#ffffff !important;
}}
body[data-theme="light"] h1,
body[data-theme="light"] h2,
body[data-theme="light"] h3,
body[data-theme="light"] h4,
body[data-theme="light"] .settings-header-title,
body[data-theme="light"] .settings-section h3,
body[data-theme="light"] .maintenance-report-header h4,
body[data-theme="light"] .import-preview-item h4,
body[data-theme="light"] .last-import-panel h4,
body[data-theme="light"] .inventory-recovery-panel h3 {{
    color:#17212b !important;
}}
body[data-theme="light"] .settings-advanced summary {{
    color:#17212b !important;
    background:#d5dbe1 !important;
}}
body[data-theme="light"] .settings-section-description {{
    color:#315f62 !important;
}}
body[data-theme="light"] .spoolman-connection-note {{
    color:#2f6870 !important;
}}
body[data-theme="light"] .variable-reference strong {{
    color:#ffffff !important;
}}
body[data-theme="light"] .variable-reference > strong:first-child {{
    color:#ffffff !important;
}}
body[data-theme="light"] .orca-folder-active,
body[data-theme="light"] .orca-folder-active strong {{
    color:#ffffff !important;
}}
body[data-theme="light"] .diagnostic-export-panel label {{
    color:#17212b !important;
}}
body[data-theme="light"] .diagnostic-export-note {{
    color:#315f62 !important;
}}
body[data-theme="light"] table th {{
    color:#17212b !important;
    background:#d5dbe1 !important;
}}
body[data-theme="light"] .inventory-sort-indicator {{ color:#006f78 !important; }}
body[data-theme="light"] .inventory-spool-link {{ color:#006b75 !important; }}
body[data-theme="light"] .inventory-low-summary {{ color:#755700 !important; }}
body[data-theme="light"] tr.imported {{ opacity:1 !important; background:#e9edf1 !important; }}
body[data-theme="light"] tr.imported td {{ color:#59636e !important; }}
body[data-theme="light"] .queue-panel {{ background:#ffffff !important; color:#17212b !important; }}
body[data-theme="light"] .queue-panel * {{ color:#17212b !important; }}
body[data-theme="light"] .queue-panel button {{ color:#ffffff !important; }}
body[data-theme="light"] .last-import-panel {{
    color:#17212b !important;
    border-top-color:#78aeb5 !important;
}}
body[data-theme="light"] .last-import-summary-item {{
    color:#17212b !important;
    background:#e6ebef !important;
    border-color:#9aa7b2 !important;
}}
body[data-theme="light"] .last-import-section-title,
body[data-theme="light"] .last-import-item {{
    color:#17212b !important;
}}
body[data-theme="light"] .last-import-restart {{
    color:#4b3900 !important;
    background:#fff0b8 !important;
    border-color:#b78500 !important;
}}
body[data-theme="light"] .last-import-failure {{
    color:#671717 !important;
    background:#ffe8e8 !important;
    border-color:#c65b5b !important;
}}
body[data-theme="light"] .last-import-clear {{
    color:#ffffff !important;
    background:#315f68 !important;
}}
body[data-theme="light"] .selective-update-panel,
body[data-theme="light"] .update-target-panel,
body[data-theme="light"] .update-target-details,
body[data-theme="light"] .update-target-profile-option {{
    background:#f4f6f8 !important;
    color:#17212b !important;
}}
body[data-theme="light"] .selective-update-panel strong,
body[data-theme="light"] .selective-update-fields label,
body[data-theme="light"] .update-target-panel h3,
body[data-theme="light"] .update-target-panel h4,
body[data-theme="light"] .update-target-profile-name {{ color:#17212b !important; }}
body[data-theme="light"] .selective-update-panel .update-target-description,
body[data-theme="light"] .update-target-description,
body[data-theme="light"] .update-target-status,
body[data-theme="light"] .update-target-profile-file,
body[data-theme="light"] .update-target-empty {{ color:#315f62 !important; }}
body[data-theme="light"] .indexed-profile-summary-item,
body[data-theme="light"] .indexed-profile-legend,
body[data-theme="light"] .update-target-spool-list {{
    background:#eef2f5 !important;
    color:#17212b !important;
}}
body[data-theme="light"] .indexed-profile-summary-label,
body[data-theme="light"] .indexed-profile-summary-value,
body[data-theme="light"] .indexed-profile-legend-title,
body[data-theme="light"] .indexed-profile-legend-item {{ color:#17212b !important; }}
body[data-theme="light"] .update-target-spool-button {{ color:#ffffff !important; }}
body[data-theme="light"] .inventory-low-row {{ background:#fff4cc !important; }}
body[data-theme="light"] .inventory-low-row td {{ color:#3f3100 !important; }}
</style>

</head>

<body data-theme="{plugin_theme}">





















<div id="panel-importer"
     class="{importer_panel_class}">

<div class="page-header">

<h1>SpoolMan Importer</h1>

<button
    id="open-settings"
    class="settings-button">
    ⚙ Settings
</button>

</div>

<hr>
<div id="inventory-refresh-status" class="inventory-refresh-status" aria-live="polite">
<div id="inventory-state-card" class="inventory-refresh-status-item loading"><span class="inventory-refresh-status-label">State</span><span id="inventory-state-value" class="inventory-refresh-status-value">Loading</span></div>
<div class="inventory-refresh-status-item"><span class="inventory-refresh-status-label">Last attempt</span><span id="inventory-last-attempt" class="inventory-refresh-status-value">Starting...</span></div>
<div class="inventory-refresh-status-item"><span class="inventory-refresh-status-label">Last successful refresh</span><span id="inventory-last-success" class="inventory-refresh-status-value">Never</span></div>
<div class="inventory-refresh-status-item"><span class="inventory-refresh-status-label">Spools returned</span><span id="inventory-spool-count" class="inventory-refresh-status-value">--</span></div>
</div>
<div id="inventory-recovery-panel" class="inventory-recovery-panel" role="alert">
<h3>Inventory could not be loaded</h3>
<div id="inventory-recovery-message" class="inventory-recovery-message">The SpoolMan inventory is unavailable.</div>
<div id="inventory-recovery-details" class="inventory-recovery-details"></div>
<div id="inventory-recovery-log" class="inventory-recovery-log"></div>
<div class="inventory-recovery-actions">
<button id="retry-inventory" type="button" class="inventory-retry-button">Retry Inventory</button>
<button id="inventory-open-settings" type="button" class="inventory-settings-button">Open Settings</button>
</div>
</div>
<div class="import-layout">

<div class="inventory-panel">

<div class="inventory-view-controls">
<div class="inventory-view-control">
<label for="inventory-search">Search inventory</label>
<input id="inventory-search" type="text" placeholder="ID, brand, material, color, or status">
</div>
<div class="inventory-view-control">
<label for="inventory-material-filter">Material</label>
<select id="inventory-material-filter"><option value="">All materials</option></select>
</div>
<div class="inventory-view-control">
<label for="inventory-status-filter">Profile status</label>
<select id="inventory-status-filter">
<option value="">All statuses</option>
<option value="imported">Imported</option>
<option value="not_imported">Not imported</option>
<option value="attention">Needs attention</option>
</select>
</div>
<div class="inventory-view-control">
<label for="inventory-low-filter">Filament level</label>
<select id="inventory-low-filter">
<option value="">All levels</option>
<option value="low">Low filament only</option>
<option value="ok">Above threshold</option>
</select>
</div>

<div class="inventory-view-control">
<label for="inventory-sort">Sort by</label>
<select id="inventory-sort">
<option value="id_asc">Spool ID, low to high</option>
<option value="id_desc">Spool ID, high to low</option>
<option value="brand_asc">Brand, A to Z</option>
<option value="brand_desc">Brand, Z to A</option>
<option value="material_asc">Material, A to Z</option>
<option value="material_desc">Material, Z to A</option>
<option value="color_asc">Color, A to Z</option>
<option value="color_desc">Color, Z to A</option>
<option value="status_asc">Profile status, A to Z</option>
<option value="status_desc">Profile status, Z to A</option>
<option value="remaining_asc">Remaining, low to high</option>
<option value="remaining_desc">Remaining, high to low</option>
</select>
</div>
<button id="inventory-reset-view" type="button" class="inventory-view-reset">Reset View</button>
</div>
<div id="inventory-view-count" class="inventory-view-count">Showing 0 of 0 spools</div>

<div id="status">
Loading...
</div>












<div class="inventory-table-actions">
<button id="refresh">
Refresh Inventory
</button>

<button id="selectall">
Select All
</button>

<button id="selectnone">
Select None
</button>

<label style="margin-left:15px;">
<input id="hideimported" type="checkbox">
Hide Imported
</label>

</div>

<table>

<thead>
<tr>
<th></th>
<th data-column="status" class="inventory-sort-header" data-sort-key="status" tabindex="0" aria-sort="none">Profile Status<span class="inventory-sort-indicator"></span></th>
<th data-column="id" class="inventory-sort-header" data-sort-key="id" tabindex="0" aria-sort="none">ID<span class="inventory-sort-indicator"></span></th>
<th data-column="brand" class="inventory-sort-header" data-sort-key="brand" tabindex="0" aria-sort="none">Brand<span class="inventory-sort-indicator"></span></th>
<th data-column="material" class="inventory-sort-header" data-sort-key="material" tabindex="0" aria-sort="none">Material<span class="inventory-sort-indicator"></span></th>
<th data-column="color" class="inventory-sort-header" data-sort-key="color" tabindex="0" aria-sort="none">Color<span class="inventory-sort-indicator"></span></th>
<th data-column="remaining" class="inventory-sort-header" data-sort-key="remaining" tabindex="0" aria-sort="none">Remaining<span class="inventory-sort-indicator"></span></th>
</tr>
</thead>

<tbody id="inventory">
</tbody>

</table>

</div>










<div class="queue-panel">

<h3>Import Queue</h3>

<div id="queue-status">
Nothing queued.
</div>

<div id="queue-items">
</div>

<button
    id="confirmimport"
    class="confirm-button"
    style="display:none;">
    Import Queue
</button>
<div id="import-preview-panel" class="import-preview-panel">
<h3>Import Preview</h3>
<div class="import-preview-actions import-preview-actions-top">
<span class="import-preview-action-note">Review the changes below, then execute or cancel.</span>
<div class="import-preview-action-buttons">
<button id="execute-import-preview" type="button" class="import-preview-execute">Execute Import</button>
<button id="cancel-import-preview" type="button" class="import-preview-cancel">Cancel</button>
</div>
</div>
<div id="import-preview-summary"></div>
<div id="import-preview-items"></div>
</div>

<div
    id="last-import"
    class="last-import-panel">

<h4>Last Import</h4>

<div id="last-import-content">
</div>

<button
    id="clear-last-import"
    type="button"
    class="last-import-clear">
    Clear Results
</button>

</div>

</div>

</div>

</div>








<div id="panel-settings"
     class="{settings_panel_class}">

<div class="settings-sticky-header">

<div class="settings-header-left">

<button
    id="back-to-importer"
    type="button"
    class="settings-top-back">
    Back to Importer
</button>

<h2 class="settings-header-title">
    SpoolMan Importer Settings
</h2>

</div>

<div class="settings-header-right">

<div
    id="settings-save-status"
    class="settings-save-status saved">

<span class="settings-status-dot">
</span>

<span id="settings-save-status-text">
    Saved
</span>

</div>

<button
    id="save"
    type="button"
    class="settings-top-save"
    disabled>
    Save Settings
</button>

</div>

</div>











<div class="settings-content">






<section class="settings-section settings-quick-preferences">

<h3>Common Preferences</h3>

<p class="settings-section-description">
    Frequently adjusted appearance, inventory, tab, and import behavior options.
</p>

<div class="settings-preference-grid">
<div class="settings-preference-group">
<h4>Appearance and inventory</h4>
<div class="settings-field">
<label for="plugin_theme">Plugin Theme</label>
<select id="plugin_theme">
<option value="orca_dark" {"selected" if plugin_theme == "orca_dark" else ""}>Orca Dark</option>
<option value="midnight" {"selected" if plugin_theme == "midnight" else ""}>Midnight Blue</option>
<option value="graphite" {"selected" if plugin_theme == "graphite" else ""}>Graphite</option>
<option value="light" {"selected" if plugin_theme == "light" else ""}>Light</option>
</select>
<div class="settings-field-help">Theme changes preview immediately. Save Settings to keep the selection.</div>
</div>
<div class="settings-field">
<label for="low_filament_threshold">Low Filament Threshold (g)</label>
<input id="low_filament_threshold" type="text" value="{low_filament_threshold:g}">
<div class="settings-field-help">Use 0 to disable low-filament highlighting.</div>
</div>
</div>

<div class="settings-preference-group">
<h4>Import behavior</h4>
<div class="settings-field">

<label for="duplicate_behavior">
    Existing Preset Behavior
</label>

<select id="duplicate_behavior">

<option
    value="skip"
    {"selected" if duplicate_behavior == "skip" else ""}>
    Skip Existing
</option>

<option
    value="overwrite"
    {"selected" if duplicate_behavior == "overwrite" else ""}>
    Overwrite Existing
</option>

<option
    value="saveasnew"
    {"selected" if duplicate_behavior == "saveasnew" else ""}>
    Save As New
</option>

</select>

</div>
<div id="inheritance-resolution-setting" class="settings-field settings-navigation-target">
<label for="inheritance_behavior">Inherited Profile Resolution</label>
<select id="inheritance_behavior">
<option value="best_match" {"selected" if inheritance_behavior == "best_match" else ""}>Validate and use best generic match</option>
<option value="base_material" {"selected" if inheritance_behavior == "base_material" else ""}>Always use generic base material</option>
<option value="exact" {"selected" if inheritance_behavior == "exact" else ""}>Use exact SpoolMan material only</option>
<option value="none" {"selected" if inheritance_behavior == "none" else ""}>Do not set inheritance</option>
</select>
<div class="settings-field-help">The recommended mode uses an exact generic system preset when OrcaSlicer exposes it, then falls back to a conservative known generic base-material parent. Add Filament visibility is not required. Vendor-specific parents are never selected automatically.</div>
</div>
</div>
</div>

<div class="settings-preference-group settings-preference-columns">
<h4>Table column options</h4>
<div class="settings-field">
<span class="settings-field-label">Visible Inventory Columns</span>
<div class="inventory-column-settings">
<label><input class="inventory-column-setting" type="checkbox" value="status">Profile Status</label>
<label><input class="inventory-column-setting" type="checkbox" value="id">ID</label>
<label><input class="inventory-column-setting" type="checkbox" value="brand">Brand</label>
<label><input class="inventory-column-setting" type="checkbox" value="material">Material</label>
<label><input class="inventory-column-setting" type="checkbox" value="color">Color</label>
<label><input class="inventory-column-setting" type="checkbox" value="remaining">Remaining</label>
</div>
</div>
</div>

<div class="settings-preference-group">
<h4>Tab visibility</h4>
<label class="settings-checkbox-field">

<input
    id="show_spoolman_web_tab"
    type="checkbox"
    {"checked" if show_web_tab else ""}>

<span>
    Show SpoolMan Webpage tab
</span>

</label>
<label class="settings-checkbox-field">

<input
    id="show_spoolman_importer_tab"
    type="checkbox"
    {"checked" if show_importer_tab else ""}>

<span>
    Show SpoolMan Importer tab
</span>

</label>
<div class="settings-restart-notice">
    Changes to tab visibility require an OrcaSlicer restart.
</div>
</div>

</section>

<section class="settings-section">

<h3>Connection</h3>

<p class="settings-section-description">
    Configure the SpoolMan server used to load filament
    inventory information.
</p>

<div class="settings-field">

<label id="url-label">
    SpoolMan URL
</label>

<input
    id="url"
    type="text"
    value="{settings['spoolman_url']}">

<div
    class="spoolman-connection-note"
    style="margin-top:6px;">
    SpoolMan normally uses port 7912. For a direct connection,
    include it in the URL, for example http://192.168.1.100:7912.
    If using a reverse proxy, enter its configured address instead.
    Include http:// or https://. Browser paths, query text,
    fragments, trailing slashes, and a pasted spool API endpoint
    are cleaned automatically.
</div>

<div
    id="url-error"
    class="field-error">
    A complete SpoolMan URL is required.
</div>

<div class="spoolman-connection-actions">

<button
    id="test-spoolman-connection"
    type="button"
    class="spoolman-connection-test">
    Test Entered Connection
</button>

<span
    id="spoolman-connection-result"
    class="spoolman-connection-result">

<span class="spoolman-connection-result-dot">
</span>

<span id="spoolman-connection-result-text">
    Not tested
</span>

</span>

<span class="spoolman-connection-note">
    Tests the URL currently entered above without
    saving it. Trailing slashes, browser query text,
    fragments, and a pasted spool API endpoint are
    removed automatically for the test.
</span>

</div>

</div>

</section>








<section class="settings-section">

<h3>Preset Generation</h3>

<p class="settings-section-description">
    Configure preset naming and SpoolMan activation G-code templates.
</p>

<div class="settings-field">

<label id="naming-label">
    Naming Template
</label>

<input
    id="naming"
    type="text"
    value="{settings['naming_template']}">

</div>

<div class="settings-field">

<label id="gcode-label">
    G-Code Template
</label>

<input
    id="gcode"
    type="text"
    value="{settings['gcode_template']}">

</div>

<div class="variable-reference">

<strong>Available Template Variables</strong>
<p>
    Explicit SpoolMan source paths are the preferred form. Legacy aliases
    remain supported and are listed with the exact source they resolve to.
    Fields marked as plugin-generated do not come from SpoolMan. Empty values
    are removed and the final preset filename is sanitized for Windows.
</p>
<ul>

<li>
    <code>{{name}}</code>
    Alias for <code>{{filament.name}}</code>
</li>

<li>
    <code>{{brand}}</code>
    Alias for <code>{{vendor.name}}</code>
</li>

<li>
    <code>{{material}}</code>
    Alias for <code>{{filament.material}}</code>
</li>

<li>
    <code>{{spool_id}}</code>
    Alias for <code>{{spool.id}}</code>
</li>

<li>
    <code>{{color_hex}}</code>
    Alias for <code>{{filament.color_hex}}</code>
</li>

<li>
    <code>{{location}}</code>
    Alias for <code>{{spool.location}}</code>
</li>

<li>
    <code>{{lot_number}}</code>
    Alias for <code>{{spool.lot_nr}}</code>
</li>

<li>
    <code>{{remaining_weight}}</code>
    Alias for <code>{{spool.remaining_weight}}</code>
</li>

<li>
    <code>{{used_weight}}</code>
    Alias for <code>{{spool.used_weight}}</code>
</li>

<li>
    <code>{{remaining_length}}</code>
    Alias for <code>{{spool.remaining_length}}</code>
</li>

<li>
    <code>{{used_length}}</code>
    Alias for <code>{{spool.used_length}}</code>
</li>

<li>
    <code>{{acquired_date}}</code>
    Alias for the configured acquired-date mapping, recommended as
    <code>{{spool.extra.date_acquired}}</code>, with
    <code>{{spool.registered}}</code> as a fallback
</li>

<li>
    <code>{{first_used_date}}</code>
    Date-formatted alias for <code>{{spool.first_used}}</code>
</li>

<li>
    <code>{{last_used_date}}</code>
    Date-formatted alias for <code>{{spool.last_used}}</code>
</li>

<li>
    <code>{{registered_date}}</code>
    Date-formatted alias for <code>{{spool.registered}}</code>
</li>

<li>
    <code>{{import_date}}</code>
    Plugin-generated preset creation date; not a SpoolMan field
</li>

<li>
    <code>{{filament.name}}</code>, <code>{{filament.article_number}}</code>,
    <code>{{spool.location}}</code>, <code>{{vendor.external_id}}</code>, and
    other built-in source paths shown by <strong>Show All SpoolMan Fields</strong>
</li>

<li>
    <code>{{spool.extra.date_acquired}}</code>,
    <code>{{filament.extra.flow_ratio}}</code>, and any other discovered custom
    field path shown by <strong>Show All SpoolMan Fields</strong>
</li>

</ul>

<p>
    <strong>Naming Template example:</strong><br>
    <code>{{vendor.name}} {{filament.material}} {{filament.name}} #{{spool.id}}</code>
</p>

<p>
    <strong>G-Code Template example:</strong><br>
    <code>SET_ACTIVE_SPOOL ID={{spool_id}}</code>
</p>

</div>



</section>










<section class="settings-section">
<h3 id="spoolman-field-mappings">SpoolMan Field Mappings</h3>
<p class="settings-section-description">Map built-in or custom SpoolMan values to Orca fields. Leave a source blank to leave that target unmanaged. Discover fields first to populate custom-field suggestions.</p>
<div class="field-mapping-grid"><label class="field-mapping-row"><span>Acquired date</span><input class="field-mapping-input" data-target="acquired_date" value="{settings.get("field_mappings", {}).get("acquired_date", "")}" list="spoolman-field-sources"></label>
<label class="field-mapping-row"><span>Density</span><input class="field-mapping-input" data-target="filament_density" value="{settings.get("field_mappings", {}).get("filament_density", "")}" list="spoolman-field-sources"></label>
<label class="field-mapping-row"><span>Diameter</span><input class="field-mapping-input" data-target="filament_diameter" value="{settings.get("field_mappings", {}).get("filament_diameter", "")}" list="spoolman-field-sources"></label>
<label class="field-mapping-row"><span>Flow ratio</span><input class="field-mapping-input" data-target="filament_flow_ratio" value="{settings.get("field_mappings", {}).get("filament_flow_ratio", "")}" list="spoolman-field-sources"></label>
<label class="field-mapping-row"><span>Maximum volumetric speed</span><input class="field-mapping-input" data-target="filament_max_volumetric_speed" value="{settings.get("field_mappings", {}).get("filament_max_volumetric_speed", "")}" list="spoolman-field-sources"></label>
<label class="field-mapping-row"><span>Nozzle temperature</span><input class="field-mapping-input" data-target="nozzle_temperature" value="{settings.get("field_mappings", {}).get("nozzle_temperature", "")}" list="spoolman-field-sources"></label>
<label class="field-mapping-row"><span>Initial nozzle temperature</span><input class="field-mapping-input" data-target="nozzle_temperature_initial_layer" value="{settings.get("field_mappings", {}).get("nozzle_temperature_initial_layer", "")}" list="spoolman-field-sources"></label>
<label class="field-mapping-row"><span>Textured plate temperature</span><input class="field-mapping-input" data-target="textured_plate_temp" value="{settings.get("field_mappings", {}).get("textured_plate_temp", "")}" list="spoolman-field-sources"></label>
<label class="field-mapping-row"><span>Initial textured temperature</span><input class="field-mapping-input" data-target="textured_plate_temp_initial_layer" value="{settings.get("field_mappings", {}).get("textured_plate_temp_initial_layer", "")}" list="spoolman-field-sources"></label>
<label class="field-mapping-row"><span>Cool plate temperature</span><input class="field-mapping-input" data-target="cool_plate_temp" value="{settings.get("field_mappings", {}).get("cool_plate_temp", "")}" list="spoolman-field-sources"></label>
<label class="field-mapping-row"><span>Initial cool temperature</span><input class="field-mapping-input" data-target="cool_plate_temp_initial_layer" value="{settings.get("field_mappings", {}).get("cool_plate_temp_initial_layer", "")}" list="spoolman-field-sources"></label>
<label class="field-mapping-row"><span>Engineering plate temperature</span><input class="field-mapping-input" data-target="eng_plate_temp" value="{settings.get("field_mappings", {}).get("eng_plate_temp", "")}" list="spoolman-field-sources"></label>
<label class="field-mapping-row"><span>Initial engineering temperature</span><input class="field-mapping-input" data-target="eng_plate_temp_initial_layer" value="{settings.get("field_mappings", {}).get("eng_plate_temp_initial_layer", "")}" list="spoolman-field-sources"></label>
<label class="field-mapping-row"><span>Smooth/high-temperature plate</span><input class="field-mapping-input" data-target="hot_plate_temp" value="{settings.get("field_mappings", {}).get("hot_plate_temp", "")}" list="spoolman-field-sources"></label>
<label class="field-mapping-row"><span>Initial smooth/high-temperature</span><input class="field-mapping-input" data-target="hot_plate_temp_initial_layer" value="{settings.get("field_mappings", {}).get("hot_plate_temp_initial_layer", "")}" list="spoolman-field-sources"></label>
</div>
<datalist id="spoolman-field-sources">
<option value="filament.density"><option value="filament.diameter"><option value="filament.settings_extruder_temp"><option value="filament.settings_bed_temp"><option value="spool.extra.date_acquired">
</datalist>
<div class="maintenance-action-buttons"><button id="save-field-mappings" type="button">Save Field Mappings</button><button id="reset-field-mappings" type="button">Restore Recommended Mappings</button></div>
<div id="field-mapping-status" class="settings-field-help">Missing or invalid source values are omitted and never erase an existing Orca value.</div>
<div class="maintenance-action-buttons" style="margin-top:14px;"><button id="discover-spoolman-fields" type="button">Show All SpoolMan Fields</button></div>
<div id="spoolman-field-discovery" class="spoolman-field-discovery" style="display:none;">
<div id="spoolman-field-discovery-summary" class="spoolman-field-discovery-summary"></div>
<div style="overflow:auto;">
<table>
<thead><tr><th>Entity</th><th>Name</th><th>Source Path</th><th>Kind</th><th>Type</th><th>Unit</th><th>Populated</th><th>Sample</th><th>Mapping Status</th></tr></thead>
<tbody id="spoolman-field-discovery-body"></tbody>
</table>
</div>
</div>
</section>

<section class="settings-section">

<h3>OrcaSlicer Integration</h3>

<p class="settings-section-description">
    Detect and select the OrcaSlicer filament profile folder used for imported presets.
</p>

<div class="settings-field">

<label for="orca_filament_profile">
    Detected Orca Profile
</label>

<div class="orca-folder-controls">

<select
    id="orca_filament_profile"
    class="orca-folder-select">

<option value="">
    Select a detected Orca profile
</option>

</select>

<button
    id="use-detected-orca-folder"
    type="button"
    class="orca-folder-use-button">
    Use Selected Folder
</button>

</div>

<div
    id="orca-folder-details"
    class="orca-folder-details">
    Select a detected profile to view its filament folder.
</div>

</div>

<div class="settings-field">

<label
    id="orca-filament-dir-label"
    for="orca_filament_dir">
    Orca Filament Folder
</label>

<input
    id="orca_filament_dir"
    type="text"
    autocomplete="off">

<div
    id="orca-filament-dir-error"
    class="orca-folder-validation">
</div>

<div class="orca-folder-active">

<strong>
    Active for this OrcaSlicer session:
</strong>

<br>

<span id="active-orca-filament-dir">
    Not initialized
</span>

<br><br>

<strong>
    Resolution status:
</strong>

<br>

<span id="orca-folder-resolution-status">
    Not initialized
</span>

</div>

<div class="settings-restart-notice">
    Changes to the Orca filament folder require an OrcaSlicer restart.
</div>

</div>













</section>



<br><br>














<details id="managed-orca-profiles" class="settings-section settings-advanced">

<summary>
    Advanced: Managed Orca Profiles
</summary>

<div class="settings-advanced-content">

<div class="update-target-panel">

<div class="indexed-profile-header managed-profile-header">
<div>
<h3>Managed Orca Profiles</h3>
<p class="managed-profile-intro">Review the Orca filament presets tracked by the SpoolMan Importer. Check profile health, repair broken links, compare presets with current SpoolMan data, or optionally update selected fields across multiple existing presets.</p>
<p class="managed-profile-note">This area manages the plugin's connection to Orca presets. It does not change which preset OrcaSlicer selects for printing.</p>
</div>
</div>
<div id="managed-profile-overview" class="managed-profile-step managed-profile-status-step">
<div class="managed-profile-step-heading"><div><h4>Profile Overview</h4><p>Refresh the profile list, then preview differences between SpoolMan and linked Orca presets before making changes.</p></div></div>
<div class="managed-profile-primary-actions">
<button id="refresh-indexed-profiles" type="button" class="refresh-indexed-profiles">Refresh Profile Status</button>
<button id="preview-profile-synchronization" type="button" class="refresh-indexed-profiles managed-profile-primary-action">Preview SpoolMan Changes</button>
</div>
</div>

<div id="managed-profile-repair" class="managed-profile-step-heading managed-profile-links-heading"><div><h4>Review and Repair Linked Presets</h4><p>Every indexed SpoolMan spool is listed here, including healthy spools with one linked preset. Select a spool to review its Orca preset files, choose which preset should receive future updates, or repair missing and moved links.</p></div></div>
<p class="managed-profile-note">Relinking or changing the default update target only changes the SpoolMan Importer's index. The plugin does not move preset files or change OrcaSlicer's selected printing preset.</p>

<div
    id="indexed-profile-summary"
    class="indexed-profile-summary">
</div>

<div class="indexed-profile-filter-row">

<label for="indexed-profile-filter">
    Show spool groups
</label>

<select
    id="indexed-profile-filter"
    class="indexed-profile-filter">

<option value="all">
    All statuses
</option>

<option value="cleanup">
    Missing preset files
</option>

<option value="relink">
    Presets to relink
</option>

<option value="single">
    Single linked profile
</option>

<option value="current">
    Healthy links
</option>

<option value="warnings">
    Other warnings
</option>

</select>

<button
    id="reset-indexed-profile-view"
    type="button"
    class="indexed-profile-reset"
    title="
        Show all indexed profile-management entries
        and select the first spool in urgency order.
    ">
    Reset View
</button>

</div>




<div class="indexed-profile-legend">

<span class="indexed-profile-legend-title">
    Status:
</span>

<span class="indexed-profile-legend-item">

<span
    class="indexed-profile-legend-marker current">
</span>

Current

</span>

<span class="indexed-profile-legend-item">

<span
    class="indexed-profile-legend-marker missing">
</span>

Missing file; cleanup available

</span>

<span class="indexed-profile-legend-item">

<span
    class="indexed-profile-legend-marker moved">
</span>

Moved or renamed; relink available

</span>

<span class="indexed-profile-legend-item">

<span
    class="indexed-profile-legend-marker warning">
</span>

Review required

</span>

</div>





<div class="managed-profile-list-heading"><strong>SpoolMan spools and linked Orca presets</strong><span>The left side lists indexed SpoolMan spools. The right side lists linked Orca presets and any available repair actions.</span></div>
<div class="update-target-layout">

<div
    id="update-target-spool-list"
    class="update-target-spool-list">
</div>

<div
    id="update-target-details"
    class="update-target-details">

<div class="update-target-empty">
    Select an indexed spool to view and manage its profiles.
</div>

</div>

</div>

<details id="managed-profile-bulk-update" class="selective-update-panel managed-profile-step managed-profile-sync-step managed-profile-optional">
<summary><strong>Optional: Bulk Update Preset Fields</strong><span>Apply selected SpoolMan-derived fields across multiple existing presets. Most users do not need this during normal importing.</span></summary>
<div class="managed-profile-optional-content">
<p class="update-target-description"><strong>Typical uses:</strong> apply new flow ratios or volumetric speeds, update mapped temperatures, repair material type or inherited-profile values, or refresh vendor, color, and cost across several presets.</p>
<p class="update-target-description">These selections apply only to this bulk update operation. They are not global plugin settings and do not affect imports from the main Importer table. A field is written only when the existing preset value is missing or differs from the value generated from SpoolMan. Missing or invalid SpoolMan values are skipped, and every changed preset is backed up first.</p>
<div class="bulk-maintenance-toolbar">
<button id="select-all-managed-fields" type="button">Select All Managed Fields</button>
<button id="select-temperature-fields" type="button">Select Temperature Fields</button>
<button id="clear-managed-field-selection" type="button">Clear Selection</button>
<button id="preview-selected-field-update" type="button">Review Selected Fields</button>
</div>
<div id="bulk-maintenance-selection-summary" class="settings-field-help">No fields selected for this bulk update. These selections are temporary.</div>
<div class="managed-profile-operation-label"><strong>Choose fields for this operation</strong><span>The selection is temporary and is not saved by Save Settings.</span></div>
<div class="selective-update-fields managed-field-groups"><fieldset class="managed-field-group"><legend>Filament identity</legend><label><input type="checkbox" class="selective-update-field" value="filament_vendor"> Vendor</label><label><input type="checkbox" class="selective-update-field" value="filament_type"> Material type</label><label><input type="checkbox" class="selective-update-field" value="default_filament_colour"> Color</label><label><input type="checkbox" class="selective-update-field" value="filament_cost"> Cost</label></fieldset><fieldset class="managed-field-group"><legend>Material properties</legend><label><input type="checkbox" class="selective-update-field" value="filament_density"> Density</label><label><input type="checkbox" class="selective-update-field" value="filament_diameter"> Diameter</label><label><input type="checkbox" class="selective-update-field" value="filament_flow_ratio"> Flow ratio</label><label><input type="checkbox" class="selective-update-field" value="filament_max_volumetric_speed"> Maximum volumetric speed</label></fieldset><fieldset class="managed-field-group"><legend>Temperatures</legend><label><input type="checkbox" class="selective-update-field" value="nozzle_temperature"> Nozzle temperature</label><label><input type="checkbox" class="selective-update-field" value="nozzle_temperature_initial_layer"> Initial nozzle temperature</label><label><input type="checkbox" class="selective-update-field" value="textured_plate_temp"> Bed temperature</label><label><input type="checkbox" class="selective-update-field" value="textured_plate_temp_initial_layer"> Initial textured plate temperature</label><label><input type="checkbox" class="selective-update-field" value="cool_plate_temp"> Cool plate temperature</label><label><input type="checkbox" class="selective-update-field" value="cool_plate_temp_initial_layer"> Initial cool plate temperature</label><label><input type="checkbox" class="selective-update-field" value="eng_plate_temp"> Engineering plate temperature</label><label><input type="checkbox" class="selective-update-field" value="eng_plate_temp_initial_layer"> Initial engineering plate temperature</label><label><input type="checkbox" class="selective-update-field" value="hot_plate_temp"> Smooth/high-temperature plate temperature</label><label><input type="checkbox" class="selective-update-field" value="hot_plate_temp_initial_layer"> Initial smooth/high-temperature plate temperature</label></fieldset><fieldset class="managed-field-group"><legend>Advanced preset data</legend><label><input type="checkbox" class="selective-update-field" value="filament_start_gcode"> Start G-code</label><label><input type="checkbox" class="selective-update-field" value="filament_end_gcode"> End G-code</label><label><input type="checkbox" class="selective-update-field" value="inherits"> Inherited profile</label></fieldset></div>
<button id="apply-selective-profile-update" type="button" class="selective-update-button">Bulk Update Selected Fields</button>
<button id="apply-all-changed-profile-fields" type="button" class="selective-update-button">Bulk Update All Changed Fields</button>
</div>
</details>


</div>

</div>

</details>












<details
    id="index-folder-maintenance"
    class="settings-section settings-advanced">

<summary>
    Advanced: Index and Folder Maintenance
</summary>

<div class="settings-advanced-content">

<h3>Index and Folder Maintenance</h3>

<p class="settings-section-description">
    Detect Orca profile folders, inspect and maintain
    the SpoolMan import index, and safely clean up
    confirmed-missing index entries.
</p>

<div class="maintenance-actions">

<div class="maintenance-action-group">
<div class="maintenance-action-group-title">Detection and diagnostics</div>
<div class="maintenance-action-buttons">
<button id="detect-orca-profiles" type="button">Detect Orca Profile Folders</button>
<button id="generate-plugin-diagnostics" type="button">Plugin Diagnostics</button>
<button id="view-plugin-error-log-location" type="button">View Error Log Location</button>
<button id="clear-plugin-error-log" type="button" style="background:#8b2e2e;color:#ffffff;">Clear Error Logs</button>
</div>
<div class="diagnostic-export-panel">
<label>
<input id="diagnostic-export-include-logs" type="checkbox">
Include sanitized error-log excerpts
</label>
<div class="diagnostic-export-note">
The bundle excludes raw Settings, raw import-index data, preset contents, and SpoolMan API responses. Local file paths may remain in diagnostic summaries.
</div>
<button id="export-diagnostic-bundle" type="button" class="diagnostic-export-button">Export Diagnostic Bundle</button>
</div>
</div>

<div class="maintenance-action-group">
<div class="maintenance-action-group-title">Index inspection and cleanup</div>
<div class="maintenance-action-buttons">
<button id="scan-import-index" type="button">Scan Import Index</button>
<button id="preview-rebuilt-index" type="button">Preview Rebuilt Index</button>
<button id="preview-missing-index-cleanup" type="button">Preview Missing Cleanup</button>
<button id="remove-all-missing-index-profiles" type="button" style="background:#8b2e2e;color:#ffffff;">Remove All Missing Entries</button>
</div>
</div>

<div class="maintenance-action-group">
<div class="maintenance-action-group-title">Preset backups</div>
<div class="maintenance-action-buttons">
<button id="view-preset-backups" type="button">View Preset Backups</button>
<button id="restore-latest-preset-backup" type="button" style="background:#9a6700;color:#ffffff;">Restore Latest Preset Backup</button>
</div>
</div>

<div class="maintenance-action-group">
<div class="maintenance-action-group-title">Import-index backups and rebuild</div>
<div class="maintenance-action-buttons">
<button id="view-import-index-backups" type="button">View Index Backups</button>
<button id="backup-import-index" type="button">Backup Import Index</button>
<button id="restore-latest-index-backup" type="button" style="background:#9a6700;color:#ffffff;">Restore Latest Valid Index Backup</button>
<button id="rebuild-import-index" type="button" style="background:#9a6700;color:#ffffff;">Rebuild Import Index</button>
</div>
</div>

<div class="maintenance-action-group">
<div class="maintenance-action-group-title">Full backup and transfer</div>
<div class="maintenance-action-buttons">
<button id="create-full-backup" type="button">Create Full Backup</button>
<button id="view-full-backups" type="button">View Full Backups</button>
<button id="restore-latest-full-backup" type="button" style="background:#9a6700;color:#ffffff;">Restore Latest Valid Full Backup</button>
</div>
</div>
</div>
<p
    class="settings-section-description"
    style="margin-top:12px;">
    Detection, scanning, previews, diagnostics, and
    viewing the error-log location are read-only.
    Backup creates a timestamped index copy. Cleanup
    and rebuild create a backup before changing the
    import index. Clearing the error logs removes only
    local exception records. Orca preset files are not
    modified by these maintenance operations.
</p>

<div
    id="maintenance-report-panel"
    class="maintenance-report-panel">

<div class="maintenance-report-header">

<h4 id="maintenance-report-title">
    Maintenance Report
</h4>

<div class="maintenance-report-actions">

<button
    id="copy-maintenance-report"
    type="button"
    class="maintenance-report-copy">
    Copy Report
</button>

<button
    id="close-maintenance-report"
    type="button"
    class="maintenance-report-close">
    Close Report
</button>

</div>

</div>

<div
    id="maintenance-report-status"
    class="maintenance-report-status">
</div>

<pre
    id="maintenance-report-output"
    class="maintenance-report-output"></pre>

</div>

</div>

</details>















<section class="settings-section settings-update-section">
<h3>Plugin Updates</h3>
<p class="settings-section-description">Checks published GitHub releases only. Updates are never downloaded or installed automatically.</p>
<div class="settings-preference-grid">
<div class="settings-field">
<label for="update_channel">Update Channel</label>
<select id="update_channel">
<option value="disabled" {"selected" if update_channel == "disabled" else ""}>Disabled</option>
<option value="stable" {"selected" if update_channel == "stable" else ""}>Stable</option>
<option value="development" {"selected" if update_channel == "development" else ""}>Development</option>
</select>
<label class="settings-checkbox-field update-auto-check-field">
<input id="automatic_update_checks" type="checkbox" {"checked" if automatic_update_checks else ""}>
<span>Check automatically when the importer opens</span>
</label>
</div>
</div>
<div class="maintenance-action-buttons"><button id="check-for-updates" type="button">Check for Updates</button><button id="open-project-releases" type="button">View GitHub Releases</button><button id="open-plugin-hub" type="button">Open OrcaSlicer Plugin Hub</button></div>
<div id="update-check-result" class="update-check-result">Installed version: {PLUGIN_VERSION}. No update check has been run in this session.</div>
</section>

<section class="settings-section settings-help-section">
<h3>Help and Feedback</h3>

<p class="settings-section-description">
    Access project resources, report a problem, or suggest
    an improvement.
</p>

<div class="help-actions">

<button
    id="open-plugin-documentation"
    type="button"
    class="help-action secondary">
    View Documentation
</button>

<button
    id="report-plugin-bug"
    type="button"
    class="help-action">
    Report a Bug
</button>

<button
    id="send-plugin-feedback"
    type="button"
    class="help-action">
    Suggest a Feature
</button>

</div>

<div class="plugin-version">
    SpoolMan Importer version {PLUGIN_VERSION}<br>
    Host compatibility details are available in Plugin Diagnostics.
</div>

</section>

















</div>

</div>


<script>

let primaryProfileData =
    {primary_profile_data_json};

const orcaFilamentOptions =
    {orca_filament_options_json};
const initialInventoryVisibleColumns =
    {inventory_visible_columns_json};
const initialLowFilamentThreshold =
    Number({low_filament_threshold});

const initialOrcaFilamentDir =
    {displayed_orca_filament_dir_json};

const activeOrcaFilamentDir =
    {active_orca_filament_dir_json};

const orcaFolderResolutionStatus =
    {orca_filament_resolution_status_json};

const orcaFolderResolutionMessage =
    {orca_filament_resolution_message_json};

let selectedUpdateTargetSpoolId =
    null;
let pendingSettingsDestination = null;

let savedSettingsSnapshot =
    "";

let settingsDirty =
    false;











let pendingInventorySpoolCount = null;
let inventoryLoadingStartedAt = 0;
let inventoryRefreshGeneration = 0;
let inventoryCompletionTimer = null;
const inventoryMinimumLoadingMs = 650;

function inventoryTimestamp() {{ return new Date().toLocaleString(); }}
function setInventoryRefreshState(state, spoolCount)
{{
    const card=document.getElementById("inventory-state-card");
    const value=document.getElementById("inventory-state-value");
    const attempt=document.getElementById("inventory-last-attempt");
    const success=document.getElementById("inventory-last-success");
    const count=document.getElementById("inventory-spool-count");
    if(card) {{ card.classList.remove("loading","success","failure"); if(["loading","success","failure"].includes(state)) card.classList.add(state); }}
    if(value) value.innerText=state==="loading"?"Loading":state==="success"?"Loaded":state==="failure"?"Refresh failed":"Never loaded";
    if(state==="loading" && attempt) attempt.innerText=inventoryTimestamp();
    if(state==="success") {{ if(success) success.innerText=inventoryTimestamp(); if(count) count.innerText=String(Number(spoolCount)||0); }}
}}
function beginInventoryRefresh(text)
{{
    pendingInventorySpoolCount = null;
    inventoryLoadingStartedAt = Date.now();
    inventoryRefreshGeneration += 1;

    if(inventoryCompletionTimer !== null)
    {{
        window.clearTimeout(
            inventoryCompletionTimer
        );
        inventoryCompletionTimer = null;
    }}

    setInventoryRefreshState(
        "loading",
        null
    );
    setStatus(
        text ||
        "Loading inventory..."
    );
}}

function completeInventoryRefresh(
    state,
    spoolCount
)
{{
    const generation =
        inventoryRefreshGeneration;
    const elapsed =
        Date.now() -
        inventoryLoadingStartedAt;
    const remaining =
        Math.max(
            0,
            inventoryMinimumLoadingMs -
            elapsed
        );

    const applyCompletion = function()
    {{
        if(
            generation !==
            inventoryRefreshGeneration
        )
        {{
            return;
        }}

        inventoryCompletionTimer = null;
        setInventoryRefreshState(
            state,
            spoolCount
        );
    }};

    if(remaining > 0)
    {{
        inventoryCompletionTimer =
            window.setTimeout(
                applyCompletion,
                remaining
            );
    }}
    else
    {{
        applyCompletion();
    }}
}}
function showSpoolmanConnectionResult(
    state,
    text
)
{{
    const resultElement =
        document.getElementById(
            "spoolman-connection-result"
        );

    const resultText =
        document.getElementById(
            "spoolman-connection-result-text"
        );

    if(!resultElement)
    {{
        return;
    }}

    resultElement.classList.remove(
        "success",
        "failure",
        "testing"
    );

    if(
        state === "success"
        ||
        state === "failure"
        ||
        state === "testing"
    )
    {{
        resultElement.classList.add(
            state
        );
    }}

    if(resultText)
    {{
        resultText.innerText =
            text ||
            "Not tested";
    }}
}}
















function showSettingsSaveState(
    state,
    text
)
{{
    const status =
        document.getElementById(
            "settings-save-status"
        );

    const statusText =
        document.getElementById(
            "settings-save-status-text"
        );

    const saveButton =
        document.getElementById(
            "save"
        );

    if(status)
    {{
        status.classList.remove(
            "saved",
            "unsaved",
            "saving",
            "error"
        );

        status.classList.add(
            state
        );
    }}

    if(statusText)
    {{
        statusText.innerText =
            text;
    }}

    if(saveButton)
    {{
        saveButton.disabled =
            state !== "unsaved";
    }}
}}

let inventoryRows = [];
const selectedInventoryIds = new Set();

function updateQueue()
{{
    window.orca.postMessage({{
        action:"queue_update",
        selected:Array.from(
            selectedInventoryIds
        )
    }});
}}

function inventoryText(value)
{{
    return String(
        value === null ||
        value === undefined
            ? ""
            : value
    ).toLowerCase();
}}

function inventoryNeedsAttention(row)
{{
    const status = inventoryText(
        row.health_status
    );
    return ![
        "current",
        "not_imported"
    ].includes(status);
}}

function selectedInventoryColumns()
{{
    const selected = Array.from(
        document.querySelectorAll(".inventory-column-setting:checked")
    ).map(item => item.value);
    return selected.length ? selected : initialInventoryVisibleColumns.slice();
}}

function lowFilamentThreshold()
{{
    const input = document.getElementById("low_filament_threshold");
    const value = Number(input ? input.value : initialLowFilamentThreshold);
    return Number.isFinite(value) && value >= 0 ? value : initialLowFilamentThreshold;
}}

function spoolIsLow(row)
{{
    const threshold = lowFilamentThreshold();
    return threshold > 0 && Number(row.remaining) <= threshold;
}}

function applyInventoryColumnVisibility()
{{
    const visible = new Set(selectedInventoryColumns());
    document.querySelectorAll("[data-column]").forEach(element =>
    {{
        element.style.display = visible.has(String(element.dataset.column || "")) ? "" : "none";
    }});
}}

function initializeInventoryColumnSettings()
{{
    const visible = new Set(initialInventoryVisibleColumns);
    document.querySelectorAll(".inventory-column-setting").forEach(item =>
    {{
        item.checked = visible.has(item.value);
    }});
}}

function populateInventoryMaterialFilter()
{{
    const select = document.getElementById(
        "inventory-material-filter"
    );
    if(!select) {{ return; }}
    const currentValue = select.value;
    const materials = Array.from(
        new Set(
            inventoryRows
                .map(row => String(row.material || "").trim())
                .filter(Boolean)
        )
    ).sort((a,b) => a.localeCompare(b));
    select.innerHTML = "<option value=''>All materials</option>";
    materials.forEach(material =>
    {{
        const option = document.createElement("option");
        option.value = material;
        option.innerText = material;
        select.appendChild(option);
    }});
    select.value = materials.includes(currentValue) ? currentValue : "";
}}

function filteredInventoryRows()
{{
    const search = inventoryText(
        document.getElementById("inventory-search")?.value
    ).trim();
    const material = String(
        document.getElementById("inventory-material-filter")?.value || ""
    );
    const status = String(
        document.getElementById("inventory-status-filter")?.value || ""
    );
    const lowFilter = String(
        document.getElementById("inventory-low-filter")?.value || ""
    );
    const hideImported = Boolean(
        document.getElementById("hideimported")?.checked
    );
    const sortValue = String(
        document.getElementById("inventory-sort")?.value || "id_asc"
    );

    const rows = inventoryRows.filter(row =>
    {{
        if(hideImported && row.imported) {{ return false; }}
        if(material && String(row.material || "") !== material) {{ return false; }}
        if(status === "imported" && !row.imported) {{ return false; }}
        if(status === "not_imported" && row.imported) {{ return false; }}
        if(status === "attention" && !inventoryNeedsAttention(row)) {{ return false; }}
        if(lowFilter === "low" && !spoolIsLow(row)) {{ return false; }}
        if(lowFilter === "ok" && spoolIsLow(row)) {{ return false; }}
        if(search)
        {{
            const haystack = [
                row.id,
                row.brand,
                row.material,
                row.color,
                row.health_label,
                row.health_status
            ].map(inventoryText).join(" ");
            if(!haystack.includes(search)) {{ return false; }}
        }}
        return true;
    }});

    const textCompare = (left,right,key) =>
        String(left[key] || "").localeCompare(
            String(right[key] || ""),
            undefined,
            {{ sensitivity:"base" }}
        );

    rows.sort((left,right) =>
    {{
        if(sortValue === "id_desc") return Number(right.id) - Number(left.id);
        if(sortValue === "brand_asc") return textCompare(left,right,"brand") || Number(left.id) - Number(right.id);
        if(sortValue === "brand_desc") return textCompare(right,left,"brand") || Number(left.id) - Number(right.id);
        if(sortValue === "material_asc") return textCompare(left,right,"material") || Number(left.id) - Number(right.id);
        if(sortValue === "material_desc") return textCompare(right,left,"material") || Number(left.id) - Number(right.id);
        if(sortValue === "color_asc") return textCompare(left,right,"color") || Number(left.id) - Number(right.id);
        if(sortValue === "color_desc") return textCompare(right,left,"color") || Number(left.id) - Number(right.id);
        if(sortValue === "status_asc") return textCompare(left,right,"health_label") || Number(left.id) - Number(right.id);
        if(sortValue === "status_desc") return textCompare(right,left,"health_label") || Number(left.id) - Number(right.id);
        if(sortValue === "remaining_asc") return Number(left.remaining) - Number(right.remaining) || Number(left.id) - Number(right.id);
        if(sortValue === "remaining_desc") return Number(right.remaining) - Number(left.remaining) || Number(left.id) - Number(right.id);
        return Number(left.id) - Number(right.id);
    }});
    return rows;
}}

function setStatus(text)
{{
    document.getElementById(
        "status"
    ).innerText = text;
}}







function showInventoryRecovery(msg)
{{
    const panel = document.getElementById("inventory-recovery-panel");
    const messageElement = document.getElementById("inventory-recovery-message");
    const detailsElement = document.getElementById("inventory-recovery-details");
    const logElement = document.getElementById("inventory-recovery-log");
    const retryButton = document.getElementById("retry-inventory");
    if(!panel) {{ return; }}
    if(messageElement) {{ messageElement.innerText = msg.message || "The SpoolMan inventory could not be loaded."; }}
    if(detailsElement)
    {{
        const newLine = String.fromCharCode(10);
        detailsElement.innerText =
            "Category: " + String(msg.error_label || "Connection error") + newLine +
            "Suggested action: " + String(msg.error_guidance || "Verify the server URL and network connection.") + newLine +
            "Server: " + String(msg.server || "Not configured") + newLine +
            "Operation: " + String(msg.operation || "inventory_load");
    }}
    if(logElement)
    {{
        logElement.classList.remove("visible");
        logElement.innerText = "";
        if(msg.log_available === true)
        {{
            logElement.innerText = "Diagnostic details were written to: " + String(msg.log_path || "the plugin diagnostic log");
            logElement.classList.add("visible");
        }}
    }}
    if(retryButton) {{ retryButton.disabled = false; retryButton.innerText = "Retry Inventory"; }}
    panel.classList.add("visible");
}}
function hideInventoryRecovery()
{{
    const panel = document.getElementById("inventory-recovery-panel");
    const retryButton = document.getElementById("retry-inventory");
    if(panel) {{ panel.classList.remove("visible"); }}
    if(retryButton) {{ retryButton.disabled = false; retryButton.innerText = "Retry Inventory"; }}
}}
function escapeHtml(value)
{{
    return String(
        value === null ||
        value === undefined
            ? ""
            : value
    )
        .replace(/&/g, "&amp;")
        .replace(/</g, "&lt;")
        .replace(/>/g, "&gt;")
        .replace(/"/g, "&quot;")
        .replace(/'/g, "&#039;");
}}








function folderPathKey(value)
{{
    return String(
        value ||
        ""
    )
        .trim()
        .replace(/\\\\/g, "/")
        .replace(/[/]+$/, "")
        .toLowerCase();
}}

function folderPathEndsWithFilament(value)
{{
    const normalized =
        folderPathKey(
            value
        );

    return (
        normalized === "filament"
        ||
        normalized.endsWith(
            "/filament"
        )
    );
}}

function validateOrcaFolderInput()
{{
    const input =
        document.getElementById(
            "orca_filament_dir"
        );

    const validation =
        document.getElementById(
            "orca-filament-dir-error"
        );

    const label =
        document.getElementById(
            "orca-filament-dir-label"
        );

    if(!input || !validation)
    {{
        return false;
    }}

    const folderValue =
        input.value.trim();

    let valid =
        true;

    let validationText =
        "";

    if(!folderValue)
    {{
        valid =
            false;

        validationText =
            "Select or enter an Orca filament folder.";
    }}
    else if(
        !folderPathEndsWithFilament(
            folderValue
        )
    )
    {{
        valid =
            false;

        validationText =
            "The selected path must end with " +
            "the filament folder.";
    }}
    else
    {{
        validationText =
            "The folder format is valid. The folder " +
            "will be verified by the plugin when saved.";
    }}

    input.classList.toggle(
        "field-invalid",
        !valid
    );

    if(label)
    {{
        label.classList.toggle(
            "label-invalid",
            !valid
        );
    }}

    validation.classList.remove(
        "valid",
        "invalid"
    );

    validation.classList.add(
        "visible"
    );

    validation.classList.add(
        valid
            ? "valid"
            : "invalid"
    );

    validation.innerText =
        validationText;

    return valid;
}}








function updateOrcaFolderDetails()
{{
    const select =
        document.getElementById(
            "orca_filament_profile"
        );

    const details =
        document.getElementById(
            "orca-folder-details"
        );

    if(!select || !details)
    {{
        return;
    }}

    const selectedPath =
        select.value ||
        "";

    if(!selectedPath)
    {{
        details.innerText =
            "Select a detected profile to view " +
            "its filament folder.";

        return;
    }}

    const options =
        Array.isArray(
            orcaFilamentOptions
        )
            ? orcaFilamentOptions
            : [];

    const selectedOption =
        options.find(optionData =>
            folderPathKey(
                optionData.filament_dir
            ) ===
            folderPathKey(
                selectedPath
            )
        );

    if(!selectedOption)
    {{
        details.innerText =
            selectedPath;

        return;
    }}

    const newLine =
        String.fromCharCode(10);

    const profileName =
        String(
            selectedOption.profile_name ||
            "Unnamed profile"
        );

    const filamentDir =
        String(
            selectedOption.filament_dir ||
            ""
        );

    const presetCount =
        Number(
            selectedOption.json_file_count ||
            0
        );

    const activeText =
        selectedOption.active
            ? "Yes"
            : "No";

    details.innerText =
        "Profile: " +
        profileName +
        newLine +
        "Filament folder: " +
        filamentDir +
        newLine +
        "JSON presets: " +
        String(
            presetCount
        ) +
        newLine +
        "Active for this session: " +
        activeText;

    const scanError =
        String(
            selectedOption.scan_error ||
            ""
        ).trim();

    if(scanError)
    {{
        details.innerText +=
            newLine +
            "Scan warning: " +
            scanError;
    }}
}}

function renderOrcaFilamentOptions()
{{
    const select =
        document.getElementById(
            "orca_filament_profile"
        );

    const input =
        document.getElementById(
            "orca_filament_dir"
        );

    const activePath =
        document.getElementById(
            "active-orca-filament-dir"
        );

    const resolutionStatus =
        document.getElementById(
            "orca-folder-resolution-status"
        );

    if(
        !select
        ||
        !input
    )
    {{
        return;
    }}

    while(select.options.length > 1)
    {{
        select.remove(
            1
        );
    }}

    const options =
        Array.isArray(
            orcaFilamentOptions
        )
            ? orcaFilamentOptions
            : [];

    let matchingOptionFound =
        false;

    options.forEach(optionData =>
    {{
        const option =
            document.createElement(
                "option"
            );

        option.value =
            String(
                optionData.filament_dir ||
                ""
            );

        const profileName =
            String(
                optionData.profile_name ||
                "Unnamed profile"
            );

        const presetCount =
            Number(
                optionData.json_file_count ||
                0
            );

        option.innerText =
            profileName +
            " (" +
            String(
                presetCount
            ) +
            " preset" +
            (
                presetCount === 1
                    ? ""
                    : "s"
            ) +
            ")" +
            (
                optionData.active
                    ? " - Active"
                    : ""
            );

        if(
            folderPathKey(
                option.value
            ) ===
            folderPathKey(
                initialOrcaFilamentDir
            )
        )
        {{
            option.selected =
                true;

            matchingOptionFound =
                true;
        }}

        select.appendChild(
            option
        );
    }});

    if(
        !matchingOptionFound
        &&
        activeOrcaFilamentDir
    )
    {{
        const activeOption =
            Array.from(
                select.options
            ).find(option =>
                folderPathKey(
                    option.value
                ) ===
                folderPathKey(
                    activeOrcaFilamentDir
                )
            );

        if(activeOption)
        {{
            activeOption.selected =
                true;

            matchingOptionFound =
                true;
        }}
    }}

    if(!matchingOptionFound)
    {{
        select.selectedIndex =
            0;
    }}

    input.value =
        initialOrcaFilamentDir ||
        "";

    if(activePath)
    {{
        activePath.innerText =
            activeOrcaFilamentDir ||
            "Not configured";
    }}

    if(resolutionStatus)
    {{
        const statusText =
            orcaFolderResolutionStatus ||
            "unknown";

        const messageText =
            orcaFolderResolutionMessage ||
            "";

        if(messageText)
        {{
            const newLine =
                String.fromCharCode(10);

            resolutionStatus.innerText =
                statusText +
                newLine +
                messageText;
        }}
        else
        {{
            resolutionStatus.innerText =
                statusText;
        }}
    }}

    updateOrcaFolderDetails();

    validateOrcaFolderInput();
}}








function showMaintenanceReport(
    title,
    reportText,
    healthStatus,
    healthLabel
)
{{
    const maintenanceSection =
        document.getElementById(
            "index-folder-maintenance"
        );

    const panel =
        document.getElementById(
            "maintenance-report-panel"
        );

    const titleElement =
        document.getElementById(
            "maintenance-report-title"
        );

    const output =
        document.getElementById(
            "maintenance-report-output"
        );

    const status =
        document.getElementById(
            "maintenance-report-status"
        );

    if(
        !panel
        ||
        !titleElement
        ||
        !output
    )
    {{
        return;
    }}

    titleElement.innerText =
        title ||
        "Maintenance Report";

    output.textContent =
        reportText ||
        "No report data was returned.";

    if(status)
    {{
        status.innerText =
            "";

        status.classList.remove(
            "visible",
            "diagnostic-healthy",
            "diagnostic-attention",
            "diagnostic-configuration"
        );

        if(healthLabel)
        {{
            status.innerText =
                "Overall health: " +
                String(
                    healthLabel
                );

            if(healthStatus === "healthy")
            {{
                status.classList.add(
                    "diagnostic-healthy"
                );
            }}
            else if(
                healthStatus ===
                "attention_needed"
            )
            {{
                status.classList.add(
                    "diagnostic-attention"
                );
            }}
            else if(
                healthStatus ===
                "configuration_required"
            )
            {{
                status.classList.add(
                    "diagnostic-configuration"
                );
            }}

            status.classList.add(
                "visible"
            );
        }}
    }}

    if(maintenanceSection)
    {{
        maintenanceSection.open =
            true;
    }}

    panel.classList.add(
        "visible"
    );

    panel.scrollIntoView({{
        behavior:
            "smooth",

        block:
            "nearest"
    }});
}}








function copyMaintenanceReportText()
{{
    const output =
        document.getElementById(
            "maintenance-report-output"
        );

    if(!output)
    {{
        return;
    }}

    const reportText =
        output.textContent ||
        "";

    if(!reportText)
    {{
        window.alert(
            "There is no report text to copy."
        );

        return;
    }}

    if(
        navigator.clipboard
        &&
        navigator.clipboard.writeText
    )
    {{
        navigator.clipboard.writeText(
            reportText
        )
        .then(() =>
        {{
            showMaintenanceCopyStatus(
                "Report copied to the clipboard."
            );
        }})
        .catch(() =>
        {{
            copyMaintenanceReportFallback(
                reportText
            );
        }});

        return;
    }}

    copyMaintenanceReportFallback(
        reportText
    );
}}








function copyMaintenanceReportFallback(
    reportText
)
{{
    const temporaryTextArea =
        document.createElement(
            "textarea"
        );

    temporaryTextArea.value =
        reportText;

    temporaryTextArea.style.position =
        "fixed";

    temporaryTextArea.style.left =
        "-9999px";

    temporaryTextArea.style.top =
        "0";

    document.body.appendChild(
        temporaryTextArea
    );

    temporaryTextArea.focus();

    temporaryTextArea.select();

    let copied = false;

    try
    {{
        copied =
            document.execCommand(
                "copy"
            );
    }}
    catch(error)
    {{
        copied = false;
    }}

    document.body.removeChild(
        temporaryTextArea
    );

    if(copied)
    {{
        showMaintenanceCopyStatus(
            "Report copied to the clipboard."
        );
    }}
    else
    {{
        window.alert(
            "The report could not be copied automatically. " +
            "Select the report text and copy it manually."
        );
    }}
}}

function showMaintenanceCopyStatus(
    message
)
{{
    const status =
        document.getElementById(
            "maintenance-report-status"
        );

    if(!status)
    {{
        return;
    }}

    status.innerText =
        message;

    status.classList.add(
        "visible"
    );

    window.setTimeout(
        function()
        {{
            status.classList.remove(
                "visible"
            );
        }},
        2500
    );
}}








function applyIndexedProfileFilter(
    filterValue
)
{{
    const filter =
        document.getElementById(
            "indexed-profile-filter"
        );

    if(!filter)
    {{
        return;
    }}

    const requestedValue =
        String(
            filterValue ||
            "all"
        );

    const validValues = [
        "all",
        "cleanup",
        "relink",
        "current",
        "warnings"
    ];

    filter.value =
        validValues.includes(
            requestedValue
        )
            ? requestedValue
            : "all";

    selectedUpdateTargetSpoolId =
        null;

    renderIndexedProfileSummary();

    renderUpdateTargetSpoolList();
}}











function indexedProfileFilterValue()
{{
    const filter =
        document.getElementById(
            "indexed-profile-filter"
        );

    if(!filter)
    {{
        return "all";
    }}

    return String(
        filter.value ||
        "all"
    );
}}






function filteredPrimaryProfileData()
{{
    const data =
        Array.isArray(
            primaryProfileData
        )
            ? primaryProfileData
            : [];

    const filterValue =
        indexedProfileFilterValue();

    if(filterValue === "cleanup")
    {{
        return data.filter(
            spoolEntry =>
                Number(
                    spoolEntry.missing_profile_count ||
                    0
                ) > 0
        );
    }}

    if(filterValue === "relink")
    {{
        return data.filter(
            spoolEntry =>
                Number(
                    spoolEntry.moved_profile_count ||
                    0
                ) > 0
        );
    }}

    if(filterValue === "single")
    {{
        return data.filter(
            spoolEntry =>
                Number(spoolEntry.profile_count || 0) === 1
        );
    }}

    if(filterValue === "current")
    {{
        return data.filter(
            spoolEntry =>
                Number(
                    spoolEntry.missing_profile_count ||
                    0
                ) === 0
                &&
                Number(
                    spoolEntry.moved_profile_count ||
                    0
                ) === 0
                &&
                Number(
                    spoolEntry.other_warning_profile_count ||
                    0
                ) === 0
        );
    }}

    if(filterValue === "warnings")
    {{
        return data.filter(
            spoolEntry =>
                Number(
                    spoolEntry.other_warning_profile_count ||
                    0
                ) > 0
        );
    }}

    return data;
}}







function indexedProfileEmptyMessage()
{{
    const filterValue =
        indexedProfileFilterValue();

    if(filterValue === "cleanup")
    {{
        return (
            "No spools currently need " +
            "missing-entry cleanup."
        );
    }}

    if(filterValue === "relink")
    {{
        return (
            "No moved or renamed profiles " +
            "currently need relinking."
        );
    }}

    if(filterValue === "current")
    {{
        return (
            "No healthy multi-profile " +
            "spools were found."
        );
    }}

    if(filterValue === "warnings")
    {{
        return (
            "No ambiguous, unmanaged, " +
            "mismatched, or invalid profiles " +
            "were found."
        );
    }}

    return (
        "No multi-profile, missing-index, " +
        "moved-profile, or warning entries " +
        "were found."
    );
}}











function renderIndexedProfileSummary()
{{
    const summary =
        document.getElementById(
            "indexed-profile-summary"
        );

    if(!summary)
    {{
        return;
    }}

    const data =
        Array.isArray(
            primaryProfileData
        )
            ? primaryProfileData
            : [];

    const filteredData =
        filteredPrimaryProfileData();

    const totals = {{
        spools:
            filteredData.length,

        linked:
            0,

        current:
            0,

        single:
            0,

        missing:
            0,

        moved:
            0,

        warnings:
            0
    }};

    data.forEach(spoolEntry =>
    {{
        totals.linked +=
            Number(spoolEntry.current_profile_count || 0) +
            Number(spoolEntry.missing_profile_count || 0) +
            Number(spoolEntry.moved_profile_count || 0) +
            Number(spoolEntry.other_warning_profile_count || 0);

        totals.current +=
            Number(
                spoolEntry.current_profile_count ||
                0
            );

        if(Number(spoolEntry.profile_count || 0) === 1)
        {{
            totals.single += 1;
        }}

        totals.missing +=
            Number(
                spoolEntry.missing_profile_count ||
                0
            );

        totals.moved +=
            Number(
                spoolEntry.moved_profile_count ||
                0
            );

        totals.warnings +=
            Number(
                spoolEntry.other_warning_profile_count ||
                0
            );
    }});

    const summaryItems = [
        {{
            label:
                (
                    indexedProfileFilterValue() ===
                    "all"
                        ? "Spools with linked presets"
                        : "Spool groups shown"
                ),

            value:
                totals.spools,

            className:
                "",

            filterValue:
                "all"
        }},
        {{
            label:
                "Linked preset files",

            value:
                totals.linked,

            className:
                "",

            filterValue:
                "current"
        }},
        {{
            label:
                "Single-profile spools",

            value:
                totals.single,

            className:
                "",

            filterValue:
                "single"
        }},
        {{
            label:
                "Missing preset files",

            value:
                totals.missing,

            className:
                totals.missing > 0
                    ? "missing"
                    : "",

            filterValue:
                "cleanup"
        }},
        {{
            label:
                "Presets to relink",

            value:
                totals.moved,

            className:
                totals.moved > 0
                    ? "moved"
                    : "",

            filterValue:
                "relink"
        }},
        {{
            label:
                "Items needing review",

            value:
                totals.warnings,

            className:
                totals.warnings > 0
                    ? "warning"
                    : "",

            filterValue:
                "warnings"
        }}
    ];

    summary.innerHTML =
        "";

    summaryItems.forEach(item =>
    {{
        const summaryItem =
            document.createElement(
                "div"
            );

        summaryItem.className =
            "indexed-profile-summary-item";

        if(item.className)
        {{
            summaryItem.classList.add(
                item.className
            );
        }}

        summaryItem.dataset.filterValue =
            item.filterValue;

        summaryItem.setAttribute(
            "role",
            "button"
        );

        summaryItem.setAttribute(
            "tabindex",
            "0"
        );

        summaryItem.setAttribute(
            "aria-label",
            (
                item.label +
                ": " +
                String(
                    item.value
                ) +
                ". Apply this filter."
            )
        );

        if(
            item.filterValue ===
            indexedProfileFilterValue()
        )
        {{
            summaryItem.classList.add(
                "active"
            );
        }}

        const label =
            document.createElement(
                "span"
            );

        label.className =
            "indexed-profile-summary-label";

        label.innerText =
            item.label;

        const value =
            document.createElement(
                "span"
            );

        value.className =
            "indexed-profile-summary-value";

        value.innerText =
            String(
                item.value
            );

        summaryItem.appendChild(
            label
        );

        summaryItem.appendChild(
            value
        );

        summaryItem.onclick =
            function()
            {{
                applyIndexedProfileFilter(
                    item.filterValue
                );
            }};

        summaryItem.onkeydown =
            function(event)
            {{
                if(
                    event.key === "Enter"
                    ||
                    event.key === " "
                )
                {{
                    event.preventDefault();

                    applyIndexedProfileFilter(
                        item.filterValue
                    );
                }}
            }};

        summary.appendChild(
            summaryItem
        );
    }});
}}











function updateTargetSummary(spoolEntry)
{{
    const profiles =
        Array.isArray(
            spoolEntry.profiles
        )
            ? spoolEntry.profiles
            : [];

    const missingProfileCount =
        Number(
            spoolEntry.missing_profile_count ||
            0
        );

    if(missingProfileCount > 0)
    {{
        return (
            String(
                missingProfileCount
            ) +
            " missing profile" +
            (
                missingProfileCount === 1
                    ? ""
                    : "s"
            )
        );
    }}

    const movedProfileCount =
        Number(
            spoolEntry.moved_profile_count ||
            0
        );

    if(movedProfileCount > 0)
    {{
        return (
            String(
                movedProfileCount
            ) +
            " moved or renamed profile" +
            (
                movedProfileCount === 1
                    ? ""
                    : "s"
            )
        );
    }}

    const primaryProfile =
        profiles.find(
            profile =>
                profile.primary
                &&
                profile.validation_status ===
                    "current"
        );

    if(primaryProfile)
    {{
        return (
            primaryProfile.preset_name ||
            primaryProfile.preset_file ||
            "Target selected"
        );
    }}

    return "No default target";
}}






function confirmMovedIndexProfileRelink(
    spoolEntry,
    profile,
    relinkButton
)
{{
    const spoolId =
        String(
            spoolEntry.spool_id ||
            ""
        );

    const profileIdentifier =
        String(
            profile.profile_id ||
            profile.preset_file ||
            ""
        );

    const oldPresetFile =
        String(
            profile.preset_file ||
            "Unknown indexed preset"
        );

    const newPresetFile =
        String(
            profile.replacement_preset_file ||
            "Unknown detected preset"
        );

    if(
        !spoolId
        ||
        !profileIdentifier
        ||
        !profile.replacement_preset_file
    )
    {{
        window.alert(
            "The moved preset does not have " +
            "enough information to be relinked."
        );

        return;
    }}

    const newLine =
        String.fromCharCode(10);

    const confirmed =
        window.confirm(
            "Relink this moved or renamed preset " +
            "in the SpoolMan import index?" +
            newLine +
            newLine +
            "Spool ID: " +
            spoolId +
            newLine +
            "Previously indexed file: " +
            oldPresetFile +
            newLine +
            "Current detected file: " +
            newPresetFile +
            newLine +
            newLine +
            "Only the import index will be updated." +
            newLine +
            "The Orca preset file will not be renamed, " +
            "rewritten, moved, or deleted."
        );

    if(!confirmed)
    {{
        return;
    }}

    if(relinkButton)
    {{
        relinkButton.disabled =
            true;

        relinkButton.innerText =
            "Relinking...";
    }}

    window.orca.postMessage({{
        action:
            "relink_moved_index_profile",

        spool_id:
            spoolId,

        profile_identifier:
            profileIdentifier
    }});
}}







function confirmMissingIndexEntryRemoval(
    spoolEntry,
    profile,
    removeButton
)
{{
    const spoolId =
        String(
            spoolEntry.spool_id ||
            ""
        );

    const profileIdentifier =
        String(
            profile.profile_id ||
            profile.preset_file ||
            ""
        );

    const presetFile =
        String(
            profile.preset_file ||
            "Unknown preset"
        );

    if(!spoolId || !profileIdentifier)
    {{
        window.alert(
            "The missing index entry does not " +
            "have a valid identifier."
        );

        return;
    }}

    const newLine =
        String.fromCharCode(10);

    const confirmed =
        window.confirm(
            "Remove this missing preset entry " +
            "from the SpoolMan import index?" +
            newLine +
            newLine +
            "Spool ID: " +
            spoolId +
            newLine +
            "Preset file: " +
            presetFile +
            newLine +
            newLine +
            "Only the stale index entry will be removed." +
            newLine +
            "No Orca preset file will be deleted."
        );

    if(!confirmed)
    {{
        return;
    }}

    if(removeButton)
    {{
        removeButton.disabled =
            true;

        removeButton.innerText =
            "Removing...";
    }}

    window.orca.postMessage({{
        action:
            "remove_missing_index_profile",

        spool_id:
            spoolId,

        profile_identifier:
            profileIdentifier
    }});
}}













function renderUpdateTargetDetails(
    spoolEntry
)
{{
    const details =
        document.getElementById(
            "update-target-details"
        );

    if(!details)
    {{
        return;
    }}

    details.innerHTML = "";

    if(!spoolEntry)
    {{
        const empty =
            document.createElement(
                "div"
            );

        empty.className =
            "update-target-empty";

        empty.innerText =
            "Select an indexed spool to view " +
            "and manage its profiles.";

        details.appendChild(
            empty
        );

        return;
    }}

    const heading =
        document.createElement(
            "h4"
        );

    heading.innerText =
        "Spool " +
        String(
            spoolEntry.spool_id
        );

    details.appendChild(
        heading
    );

    const status =
        document.createElement(
            "div"
        );

    status.className =
        "update-target-status";

    status.innerText =
        spoolEntry.message ||
        (
            "Choose the preset that should be " +
            "used as the default update target."
        );

    details.appendChild(
        status
    );

    const profiles =
        Array.isArray(
            spoolEntry.profiles
        )
            ? spoolEntry.profiles
            : [];

    const profileList =
        document.createElement(
            "div"
        );

    profileList.className =
        "update-target-profile-list";

    let selectedIdentifier = "";

    profiles.forEach(
        profile =>
        {{
            const optionRow =
                document.createElement(
                    "label"
                );

            optionRow.className =
                "update-target-profile-option";

            if(
                profile.primary
                &&
                profile.validation_status ===
                    "current"
            )
            {{
                optionRow.classList.add(
                    "current"
                );
            }}

            if(
                profile.validation_status ===
                "missing"
            )
            {{
                optionRow.classList.add(
                    "missing"
                );
            }}

            if(
                profile.validation_status ===
                "moved_or_renamed"
            )
            {{
                optionRow.classList.add(
                    "moved"
                );
            }}

            const radio =
                document.createElement(
                    "input"
                );

            radio.type =
                "radio";

            radio.name =
                "update-target-profile-" +
                String(
                    spoolEntry.spool_id
                );

            radio.value =
                profile.profile_id ||
                profile.preset_file ||
                "";

            radio.disabled =
                profile.validation_status !==
                "current";

            if(
                profile.primary
                &&
                profile.validation_status ===
                    "current"
            )
            {{
                radio.checked =
                    true;

                selectedIdentifier =
                    radio.value;
            }}

            optionRow.appendChild(
                radio
            );

            const label =
                document.createElement(
                    "span"
                );

            label.className =
                "update-target-profile-label";

            const profileName =
                document.createElement(
                    "span"
                );

            profileName.className =
                "update-target-profile-name";

            profileName.innerText =
                profile.preset_name ||
                profile.preset_file ||
                "Unnamed profile";

            label.appendChild(
                profileName
            );

            const profileFile =
                document.createElement(
                    "span"
                );

            profileFile.className =
                "update-target-profile-file";

            profileFile.innerText =
                profile.preset_file ||
                "";

            label.appendChild(
                profileFile
            );

            const validationStatus =
                document.createElement(
                    "span"
                );

            validationStatus.className =
                "update-target-profile-status";

            const profileValidationStatus =
                profile.validation_status ||
                "invalid";

            if(
                profileValidationStatus ===
                "current"
            )
            {{
                validationStatus.classList.add(
                    "current"
                );

                validationStatus.innerText =
                    "Current";
            }}
            else if(
                profileValidationStatus ===
                "missing"
            )
            {{
                validationStatus.classList.add(
                    "missing"
                );

                validationStatus.innerText =
                    "Missing preset";
            }}
            else if(
                profileValidationStatus ===
                "moved_or_renamed"
            )
            {{
                validationStatus.classList.add(
                    "moved"
                );

                validationStatus.innerText =
                    "Moved or renamed";
            }}
            else
            {{
                validationStatus.classList.add(
                    "missing"
                );

                validationStatus.innerText =
                    profileValidationStatus
                        .replace(
                            /_/g,
                            " "
                        );
            }}

            validationStatus.title =
                profile.validation_message ||
                "";

            label.appendChild(
                validationStatus
            );

            if(
                profile.validation_status ===
                    "moved_or_renamed"
                &&
                profile.replacement_preset_file
            )
            {{
                const replacementFile =
                    document.createElement(
                        "span"
                    );

                replacementFile.className =
                    "update-target-replacement-file";

                replacementFile.innerText =
                    "Detected current file: " +
                    String(
                        profile.replacement_preset_file
                    );

                replacementFile.title =
                    profile.replacement_preset_path ||
                    "";

                label.appendChild(
                    replacementFile
                );
            }}

            if(
                profile.primary
                &&
                profile.validation_status ===
                    "current"
            )
            {{
                const currentMarker =
                    document.createElement(
                        "span"
                    );

                currentMarker.className =
                    "update-target-current-marker";

                currentMarker.innerText =
                    "Default update target";

                label.appendChild(
                    currentMarker
                );
            }}

            optionRow.appendChild(
                label
            );

            if(
                profile.can_remove_missing ===
                true
            )
            {{
                const removeButton =
                    document.createElement(
                        "button"
                    );

                removeButton.type =
                    "button";

                removeButton.className =
                    "remove-missing-index-entry";

                removeButton.innerText =
                    "Remove Missing Entry";

                removeButton.onclick =
                    function(event)
                    {{
                        event.preventDefault();

                        event.stopPropagation();

                        confirmMissingIndexEntryRemoval(
                            spoolEntry,
                            profile,
                            removeButton
                        );
                    }};

                optionRow.appendChild(
                    removeButton
                );
            }}

            if(
                profile.can_relink_moved ===
                true
            )
            {{
                const relinkButton =
                    document.createElement(
                        "button"
                    );

                relinkButton.type =
                    "button";

                relinkButton.className =
                    "relink-moved-index-entry";

                relinkButton.innerText =
                    "Relink Moved Preset";

                relinkButton.onclick =
                    function(event)
                    {{
                        event.preventDefault();

                        event.stopPropagation();

                        confirmMovedIndexProfileRelink(
                            spoolEntry,
                            profile,
                            relinkButton
                        );
                    }};

                optionRow.appendChild(
                    relinkButton
                );
            }}

            radio.onchange =
                function()
                {{
                    selectedIdentifier =
                        radio.value;

                    setButton.disabled =
                        !selectedIdentifier;
                }};

            profileList.appendChild(
                optionRow
            );
        }}
    );

    details.appendChild(
        profileList
    );

    const setButton =
        document.createElement(
            "button"
        );

    setButton.type =
        "button";

    setButton.className =
        "update-target-action";

    setButton.innerText =
        "Use This Profile for Future Updates";

    setButton.disabled =
        !selectedIdentifier;

    setButton.onclick =
        function()
        {{
            if(!selectedIdentifier)
            {{
                window.alert(
                    "Select a profile first."
                );

                return;
            }}

            const confirmed =
                window.confirm(
                    "Use the selected profile as " +
                    "the default update target for " +
                    "spool " +
                    String(
                        spoolEntry.spool_id
                    ) +
                    "?"
                );

            if(!confirmed)
            {{
                return;
            }}

            window.orca.postMessage({{
                action:
                    "set_primary_profile",

                spool_id:
                    String(
                        spoolEntry.spool_id
                    ),

                profile_identifier:
                    selectedIdentifier
            }});
        }};

    details.appendChild(
        setButton
    );
}}









function renderUpdateTargetSpoolList()
{{
    const list =
        document.getElementById(
            "update-target-spool-list"
        );

    if(!list)
    {{
        return;
    }}

    const filteredData =
        filteredPrimaryProfileData();

    list.innerHTML = "";

    if(filteredData.length === 0)
    {{
        const empty =
            document.createElement(
                "div"
            );

        empty.className =
            "update-target-empty";

        empty.innerText =
            indexedProfileEmptyMessage();

        list.appendChild(
            empty
        );

        selectedUpdateTargetSpoolId =
            null;

        renderUpdateTargetDetails(
            null
        );

        return;
    }}

    filteredData.forEach(
        spoolEntry =>
        {{
            const button =
                document.createElement(
                    "button"
                );

            button.type =
                "button";

            button.className =
                "update-target-spool-button";

            const missingProfileCount =
                Number(
                    spoolEntry.missing_profile_count ||
                    0
                );

            const movedProfileCount =
                Number(
                    spoolEntry.moved_profile_count ||
                    0
                );

            if(missingProfileCount > 0)
            {{
                button.classList.add(
                    "has-missing"
                );
            }}
            else if(movedProfileCount > 0)
            {{
                button.classList.add(
                    "has-moved"
                );
            }}

            button.dataset.spoolId =
                String(
                    spoolEntry.spool_id
                );

            const name =
                document.createElement(
                    "span"
                );

            name.className =
                "update-target-spool-name";

            name.innerText =
                "Spool " +
                String(
                    spoolEntry.spool_id
                );

            button.appendChild(
                name
            );

            const status =
                document.createElement(
                    "span"
                );

            status.className =
                "update-target-spool-status";

            status.innerText =
                updateTargetSummary(
                    spoolEntry
                );

            button.appendChild(
                status
            );

            if(missingProfileCount > 0)
            {{
                const warning =
                    document.createElement(
                        "span"
                    );

                warning.className =
                    "update-target-spool-warning";

                warning.innerText =
                    "Cleanup needed";

                button.appendChild(
                    warning
                );
            }}
            else if(movedProfileCount > 0)
            {{
                const relinkWarning =
                    document.createElement(
                        "span"
                    );

                relinkWarning.className =
                    "update-target-spool-relink";

                relinkWarning.innerText =
                    "Relink needed";

                button.appendChild(
                    relinkWarning
                );
            }}

            button.onclick =
                function()
                {{
                    selectedUpdateTargetSpoolId =
                        String(
                            spoolEntry.spool_id
                        );

                    document
                        .querySelectorAll(
                            ".update-target-spool-button"
                        )
                        .forEach(item =>
                        {{
                            item.classList.toggle(
                                "active",
                                item.dataset.spoolId ===
                                    selectedUpdateTargetSpoolId
                            );
                        }});

                    renderUpdateTargetDetails(
                        spoolEntry
                    );
                }};

            list.appendChild(
                button
            );
        }}
    );

    let selectedEntry =
        filteredData.find(
            spoolEntry =>
                String(
                    spoolEntry.spool_id
                ) ===
                String(
                    selectedUpdateTargetSpoolId
                )
        );

    if(!selectedEntry)
    {{
        selectedEntry =
            filteredData[0];

        selectedUpdateTargetSpoolId =
            String(
                selectedEntry.spool_id
            );
    }}

    const selectedButton =
        Array.from(
            list.querySelectorAll(
                ".update-target-spool-button"
            )
        ).find(
            button =>
                button.dataset.spoolId ===
                String(
                    selectedUpdateTargetSpoolId
                )
        );

    if(selectedButton)
    {{
        selectedButton.classList.add(
            "active"
        );
    }}

    renderUpdateTargetDetails(
        selectedEntry
    );
}}






function appendLastImportList(
    container,
    title,
    items,
    symbol
)
{{
    if(
        !Array.isArray(items)
        ||
        items.length === 0
    )
    {{
        return;
    }}

    const section =
        document.createElement(
            "div"
        );

    section.className =
        "last-import-section";

    const heading =
        document.createElement(
            "div"
        );

    heading.className =
        "last-import-section-title";

    heading.innerText =
        title;

    section.appendChild(
        heading
    );

    items.forEach(item =>
    {{
        const line =
            document.createElement(
                "div"
            );

        line.className =
            "last-import-item";

        line.innerText =
            symbol +
            " " +
            String(item);

        section.appendChild(
            line
        );
    }});

    container.appendChild(
        section
    );
}}






function renderLastImportResults(msg)
{{
    const panel =
        document.getElementById(
            "last-import"
        );

    const content =
        document.getElementById(
            "last-import-content"
        );

    if(!panel || !content)
    {{
        return;
    }}

    const created =
        Array.isArray(
            msg.created
        )
            ? msg.created
            : [];

    const updated =
        Array.isArray(
            msg.updated
        )
            ? msg.updated
            : [];

    const skipped =
        Array.isArray(
            msg.skipped
        )
            ? msg.skipped
            : [];

    const failed =
        Array.isArray(
            msg.failed
        )
            ? msg.failed
            : [];

    content.innerHTML = "";

    const summary =
        document.createElement(
            "div"
        );

    summary.className =
        "last-import-summary";

    const counts = [
        {{
            label:
                "Created",

            value:
                created.length
        }},
        {{
            label:
                "Updated",

            value:
                updated.length
        }},
        {{
            label:
                "Skipped",

            value:
                skipped.length
        }},
        {{
            label:
                "Failed",

            value:
                failed.length
        }}
    ];

    counts.forEach(count =>
    {{
        const summaryItem =
            document.createElement(
                "div"
            );

        summaryItem.className =
            "last-import-summary-item";

        summaryItem.innerText =
            count.label +
            ": " +
            String(
                count.value
            );

        summary.appendChild(
            summaryItem
        );
    }});

    content.appendChild(
        summary
    );

    appendLastImportList(
        content,
        "Created",
        created,
        "✓"
    );

    appendLastImportList(
        content,
        "Updated",
        updated,
        "↻"
    );

    appendLastImportList(
        content,
        "Skipped",
        skipped,
        "•"
    );

    if(failed.length > 0)
    {{
        const failedSection =
            document.createElement(
                "div"
            );

        failedSection.className =
            "last-import-section";

        const failedHeading =
            document.createElement(
                "div"
            );

        failedHeading.className =
            "last-import-section-title";

        failedHeading.innerText =
            "Failed";

        failedSection.appendChild(
            failedHeading
        );

        failed.forEach(failure =>
        {{
            const failureBox =
                document.createElement(
                    "div"
                );

            failureBox.className =
                "last-import-failure";

            const failureName =
                document.createElement(
                    "span"
                );

            failureName.className =
                "last-import-failure-name";

            const displayName =
                failure &&
                failure.name
                    ? failure.name
                    : "Unknown preset";

            failureName.innerText =
                "✕ " +
                String(
                    displayName
                );

            failureBox.appendChild(
                failureName
            );

            const failureReason =
                document.createElement(
                    "span"
                );

            failureReason.className =
                "last-import-failure-reason";

            const displayReason =
                failure &&
                failure.reason
                    ? failure.reason
                    : "Unknown error";

            failureReason.innerText =
                String(
                    displayReason
                );

            failureBox.appendChild(
                failureReason
            );

            failedSection.appendChild(
                failureBox
            );
        }});

        content.appendChild(
            failedSection
        );
    }}

    if(
        created.length > 0
        ||
        updated.length > 0
    )
    {{
        const restartNotice =
            document.createElement(
                "div"
            );

        restartNotice.className =
            "last-import-restart";

        restartNotice.innerText =
            "Restart OrcaSlicer to load the " +
            "created or updated profiles.";

        content.appendChild(
            restartNotice
        );
    }}

    panel.classList.add(
        "visible"
    );
}}








function profileStatusClass(status)
{{
    switch(status)
    {{
        case "current":
            return "profile-current";

        case "legacy":
            return "profile-legacy";

        case "multiple_current":
            return "profile-multiple";

        case "multiple_warning":
            return "profile-multiple-warning";

        case "not_imported":
            return "profile-not-imported";

        case "moved_or_renamed":
        case "missing":
        case "managed_unindexed":
        case "ambiguous":
        case "unmanaged":
            return "profile-warning";

        case "id_mismatch":
        case "invalid":
        case "invalid_spool":
            return "profile-error";

        default:
            return "profile-not-imported";
    }}
}}















function inventorySortValueForHeader(
    key,
    direction
)
{{
    const suffix =
        direction === "desc"
            ? "desc"
            : "asc";
    return String(key) + "_" + suffix;
}}

function updateInventorySortHeaders()
{{
    const sortSelect =
        document.getElementById(
            "inventory-sort"
        );
    const sortValue =
        sortSelect
            ? String(sortSelect.value || "id_asc")
            : "id_asc";

    document.querySelectorAll(
        ".inventory-sort-header"
    ).forEach(header =>
    {{
        const key =
            String(
                header.dataset.sortKey ||
                ""
            );
        const ascendingValue =
            inventorySortValueForHeader(
                key,
                "asc"
            );
        const descendingValue =
            inventorySortValueForHeader(
                key,
                "desc"
            );
        const indicator =
            header.querySelector(
                ".inventory-sort-indicator"
            );

        header.setAttribute(
            "aria-sort",
            sortValue === ascendingValue
                ? "ascending"
                : sortValue === descendingValue
                    ? "descending"
                    : "none"
        );

        if(indicator)
        {{
            indicator.innerText =
                sortValue === ascendingValue
                    ? "▲"
                    : sortValue === descendingValue
                        ? "▼"
                        : "";
        }}
    }});
}}

function sortInventoryByHeader(
    key
)
{{
    const sortSelect =
        document.getElementById(
            "inventory-sort"
        );
    if(!sortSelect)
    {{
        return;
    }}

    const ascendingValue =
        inventorySortValueForHeader(
            key,
            "asc"
        );
    const descendingValue =
        inventorySortValueForHeader(
            key,
            "desc"
        );

    sortSelect.value =
        sortSelect.value === ascendingValue
            ? descendingValue
            : ascendingValue;

    render(null);
}}

function render(rows)
{{
    if(Array.isArray(rows))
    {{
        inventoryRows = rows.slice();
        const validIds = new Set(
            inventoryRows.map(row => String(row.id))
        );
        Array.from(selectedInventoryIds).forEach(id =>
        {{
            if(!validIds.has(id)) selectedInventoryIds.delete(id);
        }});
        populateInventoryMaterialFilter();
    }}

    const displayRows = filteredInventoryRows();
    const visibleIds = new Set(
        displayRows.map(row => String(row.id))
    );
    let selectionChanged = false;
    Array.from(selectedInventoryIds).forEach(id =>
    {{
        if(!visibleIds.has(id))
        {{
            selectedInventoryIds.delete(id);
            selectionChanged = true;
        }}
    }});
    if(selectionChanged)
    {{
        updateQueue();
    }}
    updateInventorySortHeaders();
    const tbody = document.getElementById("inventory");
    const countElement = document.getElementById("inventory-view-count");
    if(!tbody) {{ return; }}
    tbody.innerHTML = "";

    if(countElement)
    {{
        const lowCount = inventoryRows.filter(spoolIsLow).length;
        countElement.innerHTML =
            "Showing " + displayRows.length +
            " of " + inventoryRows.length +
            " spools. <span class='inventory-low-summary'>Low filament: " + lowCount + "</span>";
    }}

    if(displayRows.length === 0)
    {{
        const emptyRow = document.createElement("tr");
        emptyRow.className = "inventory-empty-row";
        emptyRow.innerHTML = "<td colspan='7'>No spools match the current inventory view.</td>";
        tbody.appendChild(emptyRow);
        updateQueue();
        return;
    }}

    displayRows.forEach(row =>
    {{
        const tr = document.createElement("tr");
        if(row.imported) tr.className = "imported";
        const isLow = spoolIsLow(row);
        if(isLow) tr.classList.add("inventory-low-row");
        const statusClass = profileStatusClass(row.health_status);
        const correctiveAction = inventoryCorrectiveAction(row);
        const correctiveLink = correctiveAction
            ? "<a href='#' class='inventory-status-action' data-destination='" + escapeHtml(correctiveAction.destination) + "'>" + escapeHtml(correctiveAction.label) + "</a>"
            : "";
        tr.innerHTML =
            "<td><input class='spoolcheck' type='checkbox' data-id='" + escapeHtml(row.id) + "'></td>" +
            "<td data-column='status'><span class='profile-status " + statusClass + "' title='" + escapeHtml(row.health_message) + "'>" + escapeHtml(row.health_label) + "</span>" + correctiveLink + "</td>" +
            "<td data-column='id'><a class='inventory-spool-link' href='#' data-spool-id='" + escapeHtml(row.id) + "' title='Open this spool in the default web browser'>" + escapeHtml(row.id) + "</a></td>" +
            "<td data-column='brand'>" + escapeHtml(row.brand) + "</td>" +
            "<td data-column='material'>" + escapeHtml(row.material) + "</td>" +
            "<td data-column='color'>" + escapeHtml(row.color) + "</td>" +
            "<td data-column='remaining'>" + escapeHtml(row.remaining) + " g" + (isLow ? "<span class='inventory-low-badge'>Low</span>" : "") + "</td>";
        tbody.appendChild(tr);
        const checkbox = tr.querySelector(".spoolcheck");
        checkbox.checked = selectedInventoryIds.has(String(row.id));
        checkbox.onchange = function()
        {{
            const id = String(row.id);
            if(checkbox.checked) selectedInventoryIds.add(id);
            else selectedInventoryIds.delete(id);
            updateQueue();
        }};
        const statusAction = tr.querySelector(".inventory-status-action");
        if(statusAction)
        {{
            statusAction.onclick = function(event)
            {{
                event.preventDefault();
                event.stopPropagation();
                navigateToSettingsDestination(statusAction.dataset.destination, String(row.id));
            }};
        }}
        const spoolLink = tr.querySelector(".inventory-spool-link");
        if(spoolLink)
        {{
            spoolLink.onclick = function(event)
            {{
                event.preventDefault();
                event.stopPropagation();
                window.orca.postMessage({{
                    action:"open_spool_in_external_browser",
                    spool_id:String(row.id)
                }});
            }};
        }}
    }});
    applyInventoryColumnVisibility();
    updateQueue();
}}

window.orca.onMessage(function(msg)
{{
    if(msg.type === "inventory")
    {{
        pendingInventorySpoolCount = Array.isArray(msg.rows) ? msg.rows.length : 0;
        render(msg.rows);
        setStatus("");
    }}

        if(msg.type === "inventory_load_failed")
    {{
        completeInventoryRefresh("failure", null);
        showInventoryRecovery(msg);
        setStatus("Inventory unavailable. Retry or open Settings.");
    }}
    if(msg.type === "inventory_load_succeeded")
    {{
        completeInventoryRefresh("success", pendingInventorySpoolCount);
        hideInventoryRecovery();
    }}
if(msg.type === "primary_profile_data")
    {{
        primaryProfileData =
            Array.isArray(
                msg.spools
            )
                ? msg.spools
                : [];

        selectedUpdateTargetSpoolId =
            msg.selected_spool_id === null ||
            msg.selected_spool_id === undefined
                ? selectedUpdateTargetSpoolId
                : String(
                    msg.selected_spool_id
                );

        if(pendingSettingsDestination && pendingSettingsDestination.destinationId === "managed-profile-repair")
        {{
            const requestedId = String(pendingSettingsDestination.spoolId || "");
            const entry = primaryProfileData.find(item => String(item.spool_id) === requestedId);
            const filter = document.getElementById("indexed-profile-filter");
            if(entry)
            {{
                selectedUpdateTargetSpoolId = requestedId;
                if(filter)
                {{
                    filter.value = Number(entry.moved_profile_count || 0) > 0
                        ? "relink"
                        : Number(entry.missing_profile_count || 0) > 0
                            ? "cleanup"
                            : "all";
                }}
            }}
        }}

        renderIndexedProfileSummary();

        renderUpdateTargetSpoolList();

        if(pendingSettingsDestination)
        {{
            const destinationId = pendingSettingsDestination.destinationId;
            window.setTimeout(function()
            {{
                const target = document.getElementById(destinationId);
                const selectedButton = document.querySelector(
                    ".update-target-spool-button[data-spool-id='" +
                    String(selectedUpdateTargetSpoolId || "") +
                    "']"
                );
                if(selectedButton)
                {{
                    selectedButton.classList.add("active");
                    // Keep the selected spool visible without moving the whole
                    // Settings page a second time after the refresh completes.
                    selectedButton.scrollIntoView({{behavior:"auto", block:"nearest"}});
                }}
                if(target)
                {{
                    target.classList.remove("settings-destination-highlight");
                    void target.offsetWidth;
                    target.classList.add("settings-destination-highlight");
                }}
                pendingSettingsDestination = null;
            }}, 0);
        }}
    }}

    if(msg.type === "indexed_profiles_refreshed")
    {{
        const refreshButton =
            document.getElementById(
                "refresh-indexed-profiles"
            );

        if(refreshButton)
        {{
            refreshButton.disabled =
                false;

            refreshButton.innerText =
                "Refresh Profile Status";
        }}
    }}

    if(msg.type === "indexed_profiles_refresh_failed")
    {{
        const refreshButton =
            document.getElementById(
                "refresh-indexed-profiles"
            );

        if(refreshButton)
        {{
            refreshButton.disabled =
                false;

            refreshButton.innerText =
                "Refresh Profile Status";
        }}

        window.alert(
            msg.message ||
            "Indexed Profiles could not be refreshed."
        );
    }}

    if(msg.type === "bulk_missing_cleanup_complete")
    {{
        const cleanupButton =
            document.getElementById(
                "remove-all-missing-index-profiles"
            );

        if(cleanupButton)
        {{
            cleanupButton.disabled =
                false;

            cleanupButton.innerText =
                "Remove All Missing Entries";
        }}
    }}

    if(msg.type === "bulk_missing_cleanup_failed")
    {{
        const cleanupButton =
            document.getElementById(
                "remove-all-missing-index-profiles"
            );

        if(cleanupButton)
        {{
            cleanupButton.disabled =
                false;

            cleanupButton.innerText =
                "Remove All Missing Entries";
        }}
    }}

    if(msg.type === "plugin_error_log_cleared")
    {{
        const clearButton =
            document.getElementById(
                "clear-plugin-error-log"
            );

        if(clearButton)
        {{
            clearButton.disabled =
                false;

            clearButton.innerText =
                "Clear Error Logs";
        }}
    }}

    if(msg.type === "plugin_error_log_clear_failed")
    {{
        const clearButton =
            document.getElementById(
                "clear-plugin-error-log"
            );

        if(clearButton)
        {{
            clearButton.disabled =
                false;

            clearButton.innerText =
                "Clear Error Logs";
        }}
    }}

    if(msg.type === "update_check_result")
    {{
        const button = document.getElementById("check-for-updates");
        if(button) {{ button.disabled=false; button.innerText="Check for Updates"; }}
        const output = document.getElementById("update-check-result");
        if(output)
        {{
            output.classList.remove("available","failure");
            if(msg.status === "update_available") output.classList.add("available");
            if(msg.status === "check_failed") output.classList.add("failure");
            const lines = [msg.message || "Update check complete.", "Installed: " + String(msg.installed_version || ""), "Available: " + String(msg.available_version || "Not found"), "Channel: " + String(msg.channel || ""), "Checked: " + String(msg.checked_at || "")];
            if(msg.published_at) lines.push("Published: " + msg.published_at);
            if(msg.release_notes) lines.push("", msg.release_notes);
            output.innerText = lines.join(String.fromCharCode(10));
        }}
    }}
    if(msg.type === "field_mappings_saved")
    {{
        const mappings = msg.field_mappings || {{}};
        document.querySelectorAll(".field-mapping-input").forEach(input =>
        {{ input.value = mappings[input.dataset.target] || ""; }});
        const status = document.getElementById("field-mapping-status");
        if(status) status.innerText = msg.reset ? "Recommended mappings restored and saved." : "Field mappings saved.";
    }}

    if(msg.type === "spoolman_field_discovery")
    {{
        const button = document.getElementById("discover-spoolman-fields");
        if(button)
        {{
            button.disabled = false;
            button.innerText = "Show All SpoolMan Fields";
        }}
        const panel = document.getElementById("spoolman-field-discovery");
        const summary = document.getElementById("spoolman-field-discovery-summary");
        const body = document.getElementById("spoolman-field-discovery-body");
        if(panel && summary && body)
        {{
            const fields = Array.isArray(msg.fields) ? msg.fields : [];
            panel.style.display = "block";
            summary.innerText =
                fields.length + " total field(s) discovered (" + String(msg.built_in_count || 0) + " built-in, " + String(msg.custom_count || 0) + " custom) across " +
                String(msg.spool_count || 0) + " spool(s). " +
                (msg.date_acquired_found
                    ? "Spool field date_acquired is available and recognized."
                    : "Spool field date_acquired was not reported by SpoolMan.");
            body.innerHTML = "";
            fields.forEach(field =>
            {{
                const tr = document.createElement("tr");
                const values = [
                    field.entity, field.name, field.source,
                    field.custom ? "Custom" : "Built-in", field.field_type,
                    field.unit, field.populated_count, field.sample
                ];
                values.forEach(value =>
                {{
                    const td = document.createElement("td");
                    td.innerText = String(value == null ? "" : value);
                    tr.appendChild(td);
                }});
                const status = document.createElement("td");
                status.innerText = field.recognized ? "Currently mapped" : "Available";
                if(field.recognized) status.className = "spoolman-field-recognized";
                tr.appendChild(status);
                body.appendChild(tr);
                const sourceList = document.getElementById("spoolman-field-sources");
                if(sourceList)
                {{
                    const option = document.createElement("option");
                    option.value = field.source;
                    option.label = field.entity + " > " + field.name + " [" + field.key + "]";
                    sourceList.appendChild(option);
                }}
            }});
        }}
    }}

    if(
        msg.type ===
        "spoolman_connection_test_complete"
    )
    {{
        const testButton =
            document.getElementById(
                "test-spoolman-connection"
            );

        if(testButton)
        {{
            testButton.disabled =
                false;

            testButton.innerText =
                "Test Entered Connection";
        }}

        const testedCurrentField =
            msg.url_source ===
            "settings_field";

        if(msg.success === true)
        {{
            showSpoolmanConnectionResult(
                "success",
                (
                    testedCurrentField
                        ? "Entered URL connected"
                        : "Connected"
                )
            );
        }}
        else
        {{
            showSpoolmanConnectionResult(
                "failure",
                (
                    testedCurrentField
                        ? "Entered URL failed"
                        : "Connection failed"
                )
            );
        }}
    }}

    if(msg.type === "external_spool_link_result")
    {{
        window.alert(
            msg.message ||
            "The selected spool is ready in the SpoolMan tab."
        );
    }}
    if(msg.type === "status")
    {{
        setStatus(msg.message);
    }}

    if(msg.type === "settings_saved")
    {{
        const urlInput =
            document.getElementById(
                "url"
            );

        if(
            urlInput
            &&
            typeof msg.spoolman_url ===
                "string"
        )
        {{
            urlInput.value =
                msg.spoolman_url;
        }}

        markSettingsSaved();
    }}

    if(msg.type === "settings_save_failed")
    {{
        showSettingsSaveState(
            "error",
            "Save failed"
        );

        if(msg.field === "spoolman_url")
        {{
            const urlInput =
                document.getElementById(
                    "url"
                );

            const urlLabel =
                document.getElementById(
                    "url-label"
                );

            const urlError =
                document.getElementById(
                    "url-error"
                );

            if(urlInput)
            {{
                urlInput.classList.add(
                    "field-invalid"
                );

                urlInput.focus();
            }}

            if(urlLabel)
            {{
                urlLabel.classList.add(
                    "label-invalid"
                );
            }}

            if(urlError)
            {{
                urlError.innerText =
                    msg.message ||
                    "The SpoolMan URL is invalid.";

                urlError.style.display =
                    "block";
            }}
        }}

        window.alert(
            msg.message ||
            "The settings could not be saved."
        );

        window.setTimeout(
            function()
            {{
                updateSettingsDirtyState();
            }},
            1500
        );
    }}

    if(msg.type === "diagnostic_export_complete")
    {{
        const button = document.getElementById("export-diagnostic-bundle");
        if(button)
        {{
            button.disabled = false;
            button.innerText = "Export Diagnostic Bundle";
        }}
    }}

    if(msg.type === "local_preset_bundle_discovery")
    {{
        const inspectButton = document.getElementById("inspect-local-preset-bundles");
        if(inspectButton)
        {{
            inspectButton.disabled = false;
            inspectButton.innerText = "Inspect Local Preset Bundles";
        }}
        const select = document.getElementById("local-preset-bundle-select");
        const reloadButton = document.getElementById("reload-local-preset-bundle");
        const ids = Array.isArray(msg.bundle_ids) ? msg.bundle_ids : [];
        if(select)
        {{
            select.innerHTML = "";
            const placeholder = document.createElement("option");
            placeholder.value = "";
            placeholder.innerText = ids.length ? "Select a local bundle" : "No local bundles reported";
            select.appendChild(placeholder);
            ids.forEach(bundleId =>
            {{
                const option = document.createElement("option");
                option.value = String(bundleId);
                option.innerText = String(bundleId);
                select.appendChild(option);
            }});
            select.disabled = ids.length === 0;
            select.onchange = function()
            {{
                if(reloadButton)
                {{
                    reloadButton.disabled = !select.value;
                }}
            }};
        }}
        if(reloadButton)
        {{
            reloadButton.disabled = true;
            reloadButton.innerText = "Test Reload Selected Bundle";
        }}
    }}

    if(msg.type === "local_preset_bundle_reload_complete")
    {{
        const reloadButton = document.getElementById("reload-local-preset-bundle");
        if(reloadButton)
        {{
            reloadButton.disabled = false;
            reloadButton.innerText = "Test Reload Selected Bundle";
        }}
    }}

    if(msg.type === "maintenance_report")
    {{
        if(msg.report_kind === "selective_profile_update")
        {{
            const updateButton = document.getElementById("apply-selective-profile-update");
            const changedButton = document.getElementById("apply-all-changed-profile-fields");
            if(changedButton) {{ changedButton.disabled=false; changedButton.innerText="Bulk Update All Changed Fields"; }}
            if(updateButton)
            {{
                updateButton.disabled = false;
                updateButton.innerText = "Bulk Update Selected Fields";
            }}
        }}

        if(msg.report_kind === "profile_synchronization")
        {{
            const button = document.getElementById("preview-profile-synchronization");
            if(button)
            {{
                button.disabled = false;
                button.innerText = "Preview SpoolMan Changes";
            }}
        }}

        showMaintenanceReport(
            msg.title ||
            "Maintenance Report",
            msg.text ||
            "",
            msg.health_status ||
            "",
            msg.health_label ||
            ""
        );
    }}

    if(msg.type === "import_summary")
    {{
        const queueItems =
            document.getElementById(
                "queue-items"
            );

        queueItems.innerHTML = "";

        (msg.names || []).forEach(name =>
        {{
            const div =
                document.createElement(
                    "div"
                );

            div.className =
                "queue-item";

            div.innerText =
                "✓ " + name;

            queueItems.appendChild(
                div
            );
        }});

        let duplicateText = "";

        switch(msg.duplicate_mode)
        {{
            case "skip":
                duplicateText =
                    "Skip Existing";
                break;

            case "overwrite":
                duplicateText =
                    "Overwrite Existing";
                break;

            case "saveasnew":
                duplicateText =
                    "Save As New";
                break;
        }}

        document.getElementById(
            "queue-status"
        ).innerText =
            msg.count +
            " preset(s) ready for import" +
            (
                duplicateText
                    ? "\\n\\nDuplicate Mode: " +
                      duplicateText
                    : ""
            );

        document.getElementById(
            "confirmimport"
        ).style.display =
            "block";

        document.getElementById(
            "confirmimport"
        ).innerText =
            "Import " +
            msg.count +
            " Preset(s)";
    }}

    if(msg.type === "import_preview")
    {{
        const panel = document.getElementById("import-preview-panel");
        const summary = document.getElementById("import-preview-summary");
        const items = document.getElementById("import-preview-items");
        if(summary) summary.innerText = msg.count + " preset(s) reviewed. Duplicate mode: " + String(msg.duplicate_mode || "skip");
        if(items)
        {{
            items.innerHTML = "";
            (msg.items || []).forEach(item =>
            {{
                const card = document.createElement("div");
                card.className = "import-preview-item";
                const title = document.createElement("h4");
                title.innerText = item.name + " — " + String(item.action || "create").replace("_", " ");
                card.appendChild(title);
                const meta = document.createElement("div");
                meta.className = "import-preview-meta";
                const newLine = String.fromCharCode(10);
                meta.innerText =
                    "Spool ID: " +
                    item.spool_id +
                    newLine +
                    "Target: " +
                    (item.target_path || "Unavailable");
                card.appendChild(meta);
                if(item.inheritance)
                {{
                    const inheritance = document.createElement("div");
                    inheritance.className = "import-preview-inheritance";
                    const resolved = item.inheritance.resolved || "None";
                    const requested = item.inheritance.requested || "None";
                    const message = item.inheritance.message || "";
                    let guidance = "";
                    if(!item.inheritance.resolved && item.inheritance.status === "parent_unavailable")
                    {{
                        guidance = newLine +
                            "Corrective action: Enable the appropriate Generic material through " +
                            "OrcaSlicer's Add Filament dialog, then reopen Import Preview.";
                    }}
                    inheritance.innerText =
                        "Requested parent: " + requested + newLine +
                        "Resolved parent: " + resolved + newLine +
                        "Resolution: " + message + guidance;
                    card.appendChild(inheritance);
                }}
                const table = document.createElement("table");
                table.className = "import-preview-fields";
                table.innerHTML = "<thead><tr><th>Field</th><th>Existing</th><th>Proposed</th></tr></thead>";
                const body = document.createElement("tbody");
                (item.fields || []).forEach(field =>
                {{
                    const row = document.createElement("tr");
                    if(field.changed) row.className = "import-preview-changed";
                    const values = [field.label, JSON.stringify(field.existing), JSON.stringify(field.proposed)];
                    values.forEach(value => {{ const cell=document.createElement("td"); cell.innerText=String(value); row.appendChild(cell); }});
                    body.appendChild(row);
                }});
                table.appendChild(body);
                card.appendChild(table);
                items.appendChild(card);
            }});
        }}
        if(panel) panel.classList.add("visible");
    }}

    if(msg.type === "import_complete")
    {{
        renderLastImportResults(
            msg
        );

        selectedInventoryIds.clear();

        document
            .querySelectorAll(
                ".spoolcheck"
            )
            .forEach(cb =>
            {{
                cb.checked = false;
            }});

        document.getElementById(
            "queue-items"
        ).innerHTML = "";

        document.getElementById(
            "queue-status"
        ).innerText =
            "Nothing queued.";

        document.getElementById(
            "confirmimport"
        ).style.display =
            "none";

        window.orca.postMessage({{
            action:"refresh"
        }});
    }}

}});

document.getElementById("refresh").onclick =
function()
{{
    window.orca.postMessage({{
        action:"refresh"
    }});
}};









document.getElementById("retry-inventory").onclick = function()
{{
    const retryButton = document.getElementById("retry-inventory");
    if(retryButton) {{ retryButton.disabled = true; retryButton.innerText = "Retrying..."; }}
    beginInventoryRefresh("Retrying inventory...");
    window.orca.postMessage({{ action:"refresh" }});
}};
document.getElementById("inventory-open-settings").onclick = function()
{{
    activatePanel("settings");
}};
function currentSettingsSnapshot()
{{
    const url =
        document.getElementById(
            "url"
        );

    const orcaFilamentDir =
        document.getElementById(
            "orca_filament_dir"
        );

    const naming =
        document.getElementById(
            "naming"
        );

    const gcode =
        document.getElementById(
            "gcode"
        );

    const duplicateBehavior =
        document.getElementById(
            "duplicate_behavior"
        );

    const pluginTheme =
        document.getElementById(
            "plugin_theme"
        );
    const lowThreshold =
        document.getElementById(
            "low_filament_threshold"
        );

    const showWebTab =
        document.getElementById(
            "show_spoolman_web_tab"
        );

    const showImporterTab =
        document.getElementById(
            "show_spoolman_importer_tab"
        );

    return JSON.stringify({{
        spoolman_url:
            url
                ? url.value
                : "",

        orca_filament_dir:
            orcaFilamentDir
                ? orcaFilamentDir.value
                : "",

        naming_template:
            naming
                ? naming.value
                : "",

        gcode_template:
            gcode
                ? gcode.value
                : "",

        duplicate_behavior:
            duplicateBehavior
                ? duplicateBehavior.value
                : "skip",

        inheritance_behavior:
            document.getElementById("inheritance_behavior").value,

        plugin_theme:
            pluginTheme
                ? pluginTheme.value
                : "orca_dark",
        low_filament_threshold:
            lowThreshold
                ? lowFilamentThreshold()
                : initialLowFilamentThreshold,
        inventory_visible_columns:
            selectedInventoryColumns(),

        show_spoolman_web_tab:
            showWebTab
                ? showWebTab.checked
                : true,

        show_spoolman_importer_tab:
            showImporterTab
                ? showImporterTab.checked
                : true,
        update_channel: document.getElementById("update_channel")?.value || "stable",
        automatic_update_checks: document.getElementById("automatic_update_checks")?.checked === true
    }});
}}

function updateSettingsDirtyState()
{{
    settingsDirty =
        currentSettingsSnapshot() !==
        savedSettingsSnapshot;

    if(settingsDirty)
    {{
        showSettingsSaveState(
            "unsaved",
            "Unsaved changes"
        );
    }}
    else
    {{
        showSettingsSaveState(
            "saved",
            "Saved"
        );
    }}
}}

function markSettingsSaved()
{{
    savedSettingsSnapshot =
        currentSettingsSnapshot();

    settingsDirty =
        false;

    showSettingsSaveState(
        "saved",
        "Saved"
    );

    showSpoolmanConnectionResult(
        "",
        "Not tested"
    );
}}

function restoreSavedSettingsSnapshot()
{{
    if(!savedSettingsSnapshot)
    {{
        return;
    }}

    let savedValues = null;

    try
    {{
        savedValues =
            JSON.parse(
                savedSettingsSnapshot
            );
    }}
    catch(error)
    {{
        return;
    }}

    document.getElementById(
        "url"
    ).value =
        savedValues.spoolman_url ||
        "";

    const orcaFilamentInput =
        document.getElementById(
            "orca_filament_dir"
        );

    if(orcaFilamentInput)
    {{
        orcaFilamentInput.value =
            savedValues.orca_filament_dir ||
            "";
    }}

    document.getElementById(
        "naming"
    ).value =
        savedValues.naming_template ||
        "";

    document.getElementById(
        "gcode"
    ).value =
        savedValues.gcode_template ||
        "";

    document.getElementById(
        "duplicate_behavior"
    ).value =
        savedValues.duplicate_behavior ||
        "skip";

    document.getElementById(
        "plugin_theme"
    ).value =
        savedValues.plugin_theme ||
        "orca_dark";

    document.body.dataset.theme =
        savedValues.plugin_theme ||
        "orca_dark";
    document.getElementById("low_filament_threshold").value =
        String(savedValues.low_filament_threshold ?? initialLowFilamentThreshold);
    const savedColumns = new Set(savedValues.inventory_visible_columns || initialInventoryVisibleColumns);
    document.querySelectorAll(".inventory-column-setting").forEach(item =>
    {{
        item.checked = savedColumns.has(item.value);
    }});
    applyInventoryColumnVisibility();

    document.getElementById(
        "show_spoolman_web_tab"
    ).checked =
        savedValues.show_spoolman_web_tab ===
        true;

    document.getElementById(
        "show_spoolman_importer_tab"
    ).checked =
        savedValues.show_spoolman_importer_tab ===
        true;

    settingsDirty =
        false;

    validateSettings();

    validateOrcaFolderInput();

    showSettingsSaveState(
        "saved",
        "Saved"
    );
}}














function validateSettings()
{{
    let valid = true;

    const requiredFields = [
        {{
            fieldId:"url",
            labelId:"url-label",
            errorId:"url-error"
        }},
        {{
            fieldId:"naming",
            labelId:"naming-label",
            errorId:null
        }},
        {{
            fieldId:"gcode",
            labelId:"gcode-label",
            errorId:null
        }}
    ];

    requiredFields.forEach(item =>
    {{
        const field =
            document.getElementById(
                item.fieldId
            );

        const label =
            document.getElementById(
                item.labelId
            );

        const empty =
            !field.value.trim();

        field.classList.toggle(
            "field-invalid",
            empty
        );

        if(label)
        {{
            label.classList.toggle(
                "label-invalid",
                empty
            );
        }}

        if(item.errorId)
        {{
            const error =
                document.getElementById(
                    item.errorId
                );

            if(error)
            {{
                error.style.display =
                    empty
                        ? "block"
                        : "none";
            }}
        }}

        if(empty)
        {{
            valid = false;
        }}
    }});

    return valid;
}}








[
    "url",
    "naming",
    "gcode",
    "orca_filament_dir",
    "low_filament_threshold"
].forEach(fieldId =>
{{
    const field =
        document.getElementById(
            fieldId
        );

    if(!field)
    {{
        return;
    }}

    field.oninput =
        function()
        {{
            validateSettings();

            if(fieldId === "orca_filament_dir")
            {{
                validateOrcaFolderInput();
            }}

            if(fieldId === "url")
            {{
                const urlError =
                    document.getElementById(
                        "url-error"
                    );

                if(urlError)
                {{
                    urlError.innerText =
                        (
                            "A complete SpoolMan URL "
                            +
                            "is required."
                        );

                    if(field.value.trim())
                    {{
                        urlError.style.display =
                            "none";
                    }}
                }}

                showSpoolmanConnectionResult(
                    "",
                    "Entered URL not tested"
                );
            }}

            updateSettingsDirtyState();
        }};
}});






[
    "duplicate_behavior",
    "plugin_theme",
    "show_spoolman_web_tab",
    "show_spoolman_importer_tab",
    "update_channel",
    "automatic_update_checks"
].forEach(fieldId =>
{{
    const field =
        document.getElementById(
            fieldId
        );

    if(field)
    {{
        field.onchange =
            function()
            {{
                if(fieldId === "plugin_theme")
                {{
                    document.body.dataset.theme =
                        field.value ||
                        "orca_dark";
                }}
                updateSettingsDirtyState();
            }};
    }}
}});







document.querySelectorAll(".inventory-column-setting").forEach(item =>
{{
    item.onchange = function()
    {{
        if(document.querySelectorAll(".inventory-column-setting:checked").length === 0)
        {{
            item.checked = true;
            window.alert("At least one inventory column must remain visible.");
        }}
        applyInventoryColumnVisibility();
        updateSettingsDirtyState();
    }};
}});

function showRepositoryLinkPending()
{{
    window.alert(
        "The project repository link has not been " +
        "configured yet."
    );
}}

document.getElementById(
    "open-plugin-documentation"
).onclick = function() {{ window.orca.postMessage({{action:"open_project_url", target:"documentation"}}); }};

document.getElementById(
    "report-plugin-bug"
).onclick = function() {{ window.orca.postMessage({{action:"open_project_url", target:"bug_report"}}); }};

document.getElementById(
    "send-plugin-feedback"
).onclick = function() {{ window.orca.postMessage({{action:"open_project_url", target:"feature_request"}}); }};

document.getElementById(
    "orca_filament_profile"
).onchange = function()
{{
    updateOrcaFolderDetails();
}};

document.getElementById(
    "use-detected-orca-folder"
).onclick = function()
{{
    const select =
        document.getElementById(
            "orca_filament_profile"
        );

    const input =
        document.getElementById(
            "orca_filament_dir"
        );

    if(!select || !input)
    {{
        return;
    }}

    const selectedPath =
        String(
            select.value ||
            ""
        ).trim();

    if(!selectedPath)
    {{
        window.alert(
            "Select a detected Orca profile first."
        );

        return;
    }}

    input.value =
        selectedPath;

    validateOrcaFolderInput();

    updateSettingsDirtyState();
}};








document.getElementById(
    "indexed-profile-filter"
).onchange = function()
{{
    applyIndexedProfileFilter(
        this.value
    );
}};







document.getElementById(
    "reset-indexed-profile-view"
).onclick = function()
{{
    applyIndexedProfileFilter(
        "all"
    );
}};











const allManagedUpdateFields = Array.from(document.querySelectorAll(".selective-update-field")).map(input => input.value);
const temperatureManagedFields = allManagedUpdateFields.filter(field => field.includes("temp") || field.includes("temperature"));
function selectedManagedUpdateFields() {{ return Array.from(document.querySelectorAll(".selective-update-field:checked")).map(input => input.value); }}
function refreshBulkMaintenanceSelectionSummary() {{ const selected=selectedManagedUpdateFields(); const output=document.getElementById("bulk-maintenance-selection-summary"); if(output) output.innerText=selected.length ? selected.length+" field(s) selected for this bulk update. These selections are temporary and do not affect imports or plugin settings." : "No managed fields selected."; }}
function setManagedFieldSelection(fields) {{ const selected=new Set(fields); document.querySelectorAll(".selective-update-field").forEach(input => {{ input.checked=selected.has(input.value); }}); refreshBulkMaintenanceSelectionSummary(); }}
document.querySelectorAll(".selective-update-field").forEach(input => input.addEventListener("change",refreshBulkMaintenanceSelectionSummary));
document.getElementById("select-all-managed-fields").onclick=function() {{ setManagedFieldSelection(allManagedUpdateFields); }};
document.getElementById("select-temperature-fields").onclick=function() {{ setManagedFieldSelection(temperatureManagedFields); }};
document.getElementById("clear-managed-field-selection").onclick=function() {{ setManagedFieldSelection([]); }};
document.getElementById("preview-selected-field-update").onclick=function() {{ const fields=selectedManagedUpdateFields(); if(!fields.length) {{ window.alert("Select at least one managed field first."); return; }} window.alert(fields.length+" selected field(s) for this bulk update. Run Preview SpoolMan Changes to review affected profiles before applying changes."); }};
document.getElementById("apply-all-changed-profile-fields").onclick=function() {{ if(!window.confirm("Bulk update every changed managed field in comparable existing presets?"+String.fromCharCode(10)+String.fromCharCode(10)+"Unchanged fields are skipped. Every changed preset is backed up first.")) return; const button=document.getElementById("apply-all-changed-profile-fields"); button.disabled=true; button.innerText="Updating Changed Fields..."; window.orca.postMessage({{action:"apply_selective_profile_update",fields:allManagedUpdateFields,changed_only:true}}); }};
refreshBulkMaintenanceSelectionSummary();

document.getElementById("apply-selective-profile-update").onclick = function()
{{
    const fields = Array.from(
        document.querySelectorAll(".selective-update-field:checked")
    ).map(field => field.value);

    if(fields.length === 0)
    {{
        window.alert("Select at least one managed field to update.");
        return;
    }}

    const newLine = String.fromCharCode(10);
    const confirmed = window.confirm(
        "Bulk update the selected fields in all comparable existing managed presets?" +
        newLine + newLine +
        "Each changed preset will be backed up first."
    );
    if(!confirmed) {{ return; }}

    const button = document.getElementById("apply-selective-profile-update");
    button.disabled = true;
    button.innerText = "Updating Profiles...";
    window.orca.postMessage({{
        action:"apply_selective_profile_update",
        fields:fields
    }});
}};

document.getElementById("preview-profile-synchronization").onclick = function()
{{
    const button = document.getElementById("preview-profile-synchronization");
    if(button)
    {{
        button.disabled = true;
        button.innerText = "Reviewing Profiles...";
    }}
    window.orca.postMessage({{ action:"preview_profile_synchronization" }});
}};

document.getElementById(
    "refresh-indexed-profiles"
).onclick = function()
{{
    const refreshButton =
        document.getElementById(
            "refresh-indexed-profiles"
        );

    if(refreshButton)
    {{
        refreshButton.disabled =
            true;

        refreshButton.innerText =
            "Refreshing...";
    }}

    window.orca.postMessage({{
        action:
            "refresh_indexed_profiles",

        selected_spool_id:
            selectedUpdateTargetSpoolId ||
            ""
    }});
}};















document.getElementById(
    "copy-maintenance-report"
).onclick = function()
{{
    copyMaintenanceReportText();
}};

document.getElementById(
    "close-maintenance-report"
).onclick = function()
{{
    const panel =
        document.getElementById(
            "maintenance-report-panel"
        );

    const output =
        document.getElementById(
            "maintenance-report-output"
        );

    const status =
        document.getElementById(
            "maintenance-report-status"
        );

    if(panel)
    {{
        panel.classList.remove(
            "visible"
        );
    }}

    if(output)
    {{
        output.textContent = "";
    }}

    if(status)
    {{
        status.innerText = "";

        status.classList.remove(
            "visible"
        );
    }}
}};








document.getElementById(
    "detect-orca-profiles"
).onclick = function()
{{
    window.orca.postMessage({{
        action:
            "detect_orca_profiles"
    }});
}};






document.getElementById(
    "generate-plugin-diagnostics"
).onclick = function()
{{
    window.orca.postMessage({{
        action:
            "generate_plugin_diagnostics"
    }});
}};






document.getElementById("discover-spoolman-fields").onclick = function()
{{
    const button = document.getElementById("discover-spoolman-fields");
    button.disabled = true;
    button.innerText = "Loading Fields...";
    window.orca.postMessage({{action:"discover_spoolman_fields"}});
}};

document.getElementById("save-field-mappings").onclick = function()
{{
    const mappings = {{}};
    document.querySelectorAll(".field-mapping-input").forEach(input =>
    {{ mappings[input.dataset.target] = input.value.trim(); }});
    window.orca.postMessage({{action:"save_field_mappings", field_mappings:mappings}});
}};
document.getElementById("reset-field-mappings").onclick = function()
{{ window.orca.postMessage({{action:"reset_field_mappings"}}); }};

document.getElementById("export-diagnostic-bundle").onclick = function()
{{
    const includeLogs = document.getElementById("diagnostic-export-include-logs").checked;
    const newLine = String.fromCharCode(10);
    const confirmed = window.confirm(
        "Create a diagnostic export bundle?" + newLine + newLine +
        "The bundle includes a sanitized diagnostic report and index summary." + newLine +
        (includeLogs
            ? "Sanitized error-log excerpts will also be included. Local file paths may remain."
            : "Error logs will not be included.")
    );
    if(!confirmed) {{ return; }}

    const button = document.getElementById("export-diagnostic-bundle");
    button.disabled = true;
    button.innerText = "Creating Bundle...";

    window.orca.postMessage({{
        action:"export_diagnostic_bundle",
        include_error_logs:includeLogs
    }});
}};

document.getElementById(
    "view-plugin-error-log-location"
).onclick = function()
{{
    window.orca.postMessage({{
        action:
            "view_plugin_error_log_location"
    }});
}};






document.getElementById(
    "clear-plugin-error-log"
).onclick = function()
{{
    const newLine =
        String.fromCharCode(10);

    const confirmed =
        window.confirm(
            "Clear the SpoolMan Importer " +
            "diagnostic error logs?" +
            newLine +
            newLine +
            "This removes only these local files " +
            "when they exist:" +
            newLine +
            "spoolman_plugin_errors.log" +
            newLine +
            "spoolman_plugin_errors.previous.log" +
            newLine +
            newLine +
            "The import index, index backups, " +
            "Settings, and Orca preset files " +
            "will not be changed."
        );

    if(!confirmed)
    {{
        return;
    }}

    const clearButton =
        document.getElementById(
            "clear-plugin-error-log"
        );

    if(clearButton)
    {{
        clearButton.disabled =
            true;

        clearButton.innerText =
            "Clearing Error Logs...";
    }}

    window.orca.postMessage({{
        action:
            "clear_plugin_error_log"
    }});
}};









document.getElementById(
    "scan-import-index"
).onclick = function()
{{
    window.orca.postMessage({{
        action:"scan_import_index"
    }});
}};


document.getElementById(
    "preview-rebuilt-index"
).onclick = function()
{{
    window.orca.postMessage({{
        action:"preview_rebuilt_index"
    }});
}};


document.getElementById(
    "preview-missing-index-cleanup"
).onclick = function()
{{
    window.orca.postMessage({{
        action:
            "preview_missing_index_cleanup"
    }});
}};




document.getElementById(
    "remove-all-missing-index-profiles"
).onclick = function()
{{
    const newLine =
        String.fromCharCode(10);

    const confirmed =
        window.confirm(
            "Remove every import-index profile " +
            "that is currently confirmed missing?" +
            newLine +
            newLine +
            "The plugin will rescan and revalidate " +
            "every candidate before cleanup." +
            newLine +
            "The import index will be backed up first." +
            newLine +
            newLine +
            "Moved, renamed, ambiguous, current, " +
            "unmanaged, and mismatched entries " +
            "will not be removed." +
            newLine +
            newLine +
            "No Orca preset file will be deleted, " +
            "renamed, moved, or rewritten."
        );

    if(!confirmed)
    {{
        return;
    }}

    const cleanupButton =
        document.getElementById(
            "remove-all-missing-index-profiles"
        );

    if(cleanupButton)
    {{
        cleanupButton.disabled =
            true;

        cleanupButton.innerText =
            "Removing Missing Entries...";
    }}

    window.orca.postMessage({{
        action:
            "remove_all_missing_index_profiles"
    }});
}};





document.getElementById("create-full-backup").onclick = function()
{{
    window.orca.postMessage({{ action:"create_full_backup" }});
}};
document.getElementById("view-full-backups").onclick = function()
{{
    window.orca.postMessage({{ action:"view_full_backups" }});
}};
document.getElementById("restore-latest-full-backup").onclick = function()
{{
    const newLine = String.fromCharCode(10);
    const confirmed = window.confirm(
        "Restore the latest valid full backup?" + newLine + newLine +
        "The current plugin settings, import index, and every JSON preset in the active filament folder will be backed up first." + newLine + newLine +
        "The restored preset set will replace all JSON presets in the active filament folder."
    );
    if(!confirmed) {{ return; }}
    window.orca.postMessage({{ action:"restore_latest_full_backup" }});
}};

document.getElementById("view-preset-backups").onclick = function()
{{
    window.orca.postMessage({{ action:"view_preset_backups" }});
}};

document.getElementById("restore-latest-preset-backup").onclick = function()
{{
    const newLine = String.fromCharCode(10);
    const confirmed = window.confirm(
        "Restore the newest valid preset backup?" + newLine + newLine +
        "The current target preset will be backed up first when it exists."
    );
    if(!confirmed) {{ return; }}
    window.orca.postMessage({{ action:"restore_latest_preset_backup" }});
}};

document.getElementById("view-import-index-backups").onclick = function()
{{
    window.orca.postMessage({{ action:"view_import_index_backups" }});
}};

document.getElementById("restore-latest-index-backup").onclick = function()
{{
    const newLine = String.fromCharCode(10);
    const confirmed = window.confirm(
        "Restore the newest valid import-index backup?" + newLine + newLine +
        "The active index will be backed up first." + newLine +
        "Orca preset files will not be modified."
    );
    if(!confirmed) {{ return; }}
    window.orca.postMessage({{ action:"restore_latest_index_backup" }});
}};

document.getElementById(
    "backup-import-index"
).onclick = function()
{{
    window.orca.postMessage({{
        action:"backup_import_index"
    }});
}};



document.getElementById(
    "rebuild-import-index"
).onclick = function()
{{
    const newLine =
        String.fromCharCode(10);

    const confirmed =
        window.confirm(
            "Rebuild the SpoolMan import index?" +
            newLine +
            newLine +
            "The current index will be backed up first." +
            newLine +
            "No Orca preset files will be modified."
        );

    if(!confirmed)
    {{
        return;
    }}

    window.orca.postMessage({{
        action:"rebuild_import_index"
    }});
}};







document.getElementById(
    "test-spoolman-connection"
).onclick = function()
{{
    const testButton =
        document.getElementById(
            "test-spoolman-connection"
        );

    const urlInput =
        document.getElementById(
            "url"
        );

    const enteredUrl =
        urlInput
            ? urlInput.value
            : "";

    if(testButton)
    {{
        testButton.disabled =
            true;

        testButton.innerText =
            "Testing Connection...";
    }}

    showSpoolmanConnectionResult(
        "testing",
        "Testing..."
    );

    window.orca.postMessage({{
        action:
            "test_spoolman_connection",

        spoolman_url:
            enteredUrl
    }});
}};

document.getElementById("check-for-updates").onclick = function()
{{
    const button=document.getElementById("check-for-updates");
    button.disabled=true; button.innerText="Checking...";
    window.orca.postMessage({{action:"check_for_updates", channel:document.getElementById("update_channel").value}});
}};
document.getElementById("open-project-releases").onclick = function() {{ window.orca.postMessage({{action:"open_project_url", target:"releases"}}); }};
document.getElementById("open-plugin-hub").onclick = function() {{ window.orca.postMessage({{action:"open_project_url", target:"plugin_hub"}}); }};

document.getElementById(
    "save"
).onclick = function()
{{
    if(!validateSettings())
    {{
        window.alert(
            "Complete the highlighted settings before saving."
        );

        showSettingsSaveState(
            "unsaved",
            "Unsaved changes"
        );

        return;
    }}

    if(!validateOrcaFolderInput())
    {{
        window.alert(
            "Select a valid Orca filament folder " +
            "before saving."
        );

        showSettingsSaveState(
            "unsaved",
            "Unsaved changes"
        );

        return;
    }}

    showSettingsSaveState(
        "saving",
        "Saving..."
    );

    window.orca.postMessage({{
        action:
            "save_settings",

        spoolman_url:
            document.getElementById(
                "url"
            ).value,

        orca_filament_dir:
            document.getElementById(
                "orca_filament_dir"
            ).value,

        naming_template:
            document.getElementById(
                "naming"
            ).value,

        gcode_template:
            document.getElementById(
                "gcode"
            ).value,

        duplicate_behavior:
            document.getElementById(
                "duplicate_behavior"
            ).value,

        inheritance_behavior:
            document.getElementById("inheritance_behavior").value,

        plugin_theme:
            document.getElementById(
                "plugin_theme"
            ).value,
        low_filament_threshold:
            lowFilamentThreshold(),
        inventory_visible_columns:
            selectedInventoryColumns(),

        show_spoolman_web_tab:
            document.getElementById(
                "show_spoolman_web_tab"
            ).checked,

        show_spoolman_importer_tab:
            document.getElementById(
                "show_spoolman_importer_tab"
            ).checked,
        update_channel: document.getElementById("update_channel").value,
        automatic_update_checks: document.getElementById("automatic_update_checks").checked
    }});
}};





document.querySelectorAll(
    ".inventory-sort-header"
).forEach(header =>
{{
    header.onclick = function()
    {{
        sortInventoryByHeader(
            header.dataset.sortKey
        );
    }};

    header.onkeydown = function(event)
    {{
        if(
            event.key === "Enter"
            ||
            event.key === " "
        )
        {{
            event.preventDefault();
            sortInventoryByHeader(
                header.dataset.sortKey
            );
        }}
    }};
}});

document.getElementById("selectall").onclick =
function()
{{
    document.querySelectorAll(".spoolcheck")
        .forEach(cb =>
        {{
            cb.checked = true;
            selectedInventoryIds.add(String(cb.dataset.id));
        }});
    updateQueue();
}};

document.getElementById("selectnone").onclick =
function()
{{
    selectedInventoryIds.clear();
    document.querySelectorAll(".spoolcheck")
        .forEach(cb => cb.checked = false);
    updateQueue();
}};

document.getElementById("hideimported").onchange = function()
{{
    render(null);
}};

["inventory-material-filter","inventory-status-filter","inventory-low-filter","inventory-sort"]
    .forEach(id =>
    {{
        document.getElementById(id).onchange = function()
        {{
            render(null);
        }};
    }});

document.getElementById("inventory-search").oninput = function()
{{
    render(null);
}};

document.getElementById("inventory-reset-view").onclick = function()
{{
    document.getElementById("inventory-search").value = "";
    document.getElementById("inventory-material-filter").value = "";
    document.getElementById("inventory-status-filter").value = "";
    document.getElementById("inventory-low-filter").value = "";
    document.getElementById("inventory-sort").value = "id_asc";
    document.getElementById("hideimported").checked = false;
    render(null);
}};




function inventoryCorrectiveAction(row)
{{
    const status = String(row.health_status || "");
    if(["invalid_inheritance", "inheritance_incompatible"].includes(status))
    {{
        return {{label:"Review inheritance", destination:"inheritance-resolution-setting"}};
    }}
    if(["missing", "moved_or_renamed", "managed_unindexed", "multiple_warning", "multiple_current", "id_mismatch"].includes(status))
    {{
        return {{
            label: status === "moved_or_renamed" ? "Relink preset" : "Review linked preset",
            destination: "managed-profile-repair"
        }};
    }}
    if(["spoolman_changed", "locally_modified"].includes(status))
    {{
        return {{label:"Preview changes", destination:"managed-profile-overview"}};
    }}
    if(["invalid_mapping", "mapping_unavailable"].includes(status))
    {{
        return {{label:"Review field mappings", destination:"spoolman-field-mappings"}};
    }}
    return null;
}}

function navigateToSettingsDestination(destinationId, spoolId)
{{
    activatePanel("settings");
    let target = document.getElementById(destinationId);
    const managedSection = document.getElementById("managed-orca-profiles");
    if(destinationId && destinationId.indexOf("managed-profile-") === 0 && managedSection)
    {{
        managedSection.open = true;
    }}
    if(destinationId === "managed-profile-repair")
    {{
        selectedUpdateTargetSpoolId = String(spoolId || "");
        const existingEntry = Array.isArray(primaryProfileData)
            ? primaryProfileData.find(item => String(item.spool_id) === selectedUpdateTargetSpoolId)
            : null;
        const filter = document.getElementById("indexed-profile-filter");
        if(existingEntry && filter)
        {{
            filter.value = Number(existingEntry.moved_profile_count || 0) > 0
                ? "relink"
                : Number(existingEntry.missing_profile_count || 0) > 0
                    ? "cleanup"
                    : "all";
        }}
        renderIndexedProfileSummary();
        renderUpdateTargetSpoolList();
        target = document.getElementById(destinationId);
        if(target)
        {{
            // Move to the requested area immediately. The local refresh below
            // updates the data in place and must not cause a delayed page jump.
            target.scrollIntoView({{behavior:"auto", block:"start"}});
            target.classList.remove("settings-destination-highlight");
            void target.offsetWidth;
            target.classList.add("settings-destination-highlight");
        }}
        pendingSettingsDestination = {{
            destinationId: destinationId,
            spoolId: selectedUpdateTargetSpoolId
        }};
        // Refresh the local index/preset scan and have Python echo the selected
        // spool ID back with the new data. This avoids losing the requested
        // spool when the Importer table is fresher than the Settings snapshot.
        window.orca.postMessage({{
            action:"refresh_indexed_profiles",
            selected_spool_id:selectedUpdateTargetSpoolId
        }});
    }}
    else
    {{
        pendingSettingsDestination = null;
    }}
    if(destinationId !== "managed-profile-repair")
    {{
        window.setTimeout(function()
        {{
            target = document.getElementById(destinationId);
            if(target)
            {{
                target.scrollIntoView({{behavior:"smooth", block:"start"}});
                target.classList.remove("settings-destination-highlight");
                void target.offsetWidth;
                target.classList.add("settings-destination-highlight");
            }}
        }}, 50);
    }}
}}

function activatePanel(name)
{{
    document
        .querySelectorAll(".tab-panel")
        .forEach(panel =>
        {{
            panel.classList.remove(
                "active"
            );
        }});

    const targetPanel =
        document.getElementById(
            "panel-" + name
        );

    if(targetPanel)
    {{
        targetPanel.classList.add(
            "active"
        );
    }}
}}


document.getElementById(
    "open-settings"
).onclick = function()
{{
    activatePanel(
        "settings"
    );
}};

document.getElementById(
    "back-to-importer"
).onclick = function()
{{
    updateSettingsDirtyState();

    if(settingsDirty)
    {{
        const newLine =
            String.fromCharCode(10);

        const leaveWithoutSaving =
            window.confirm(
                "You have unsaved settings." +
                newLine +
                newLine +
                "Leave Settings without saving?"
            );

        if(!leaveWithoutSaving)
        {{
            return;
        }}

        restoreSavedSettingsSnapshot();
    }}

    activatePanel(
        "importer"
    );
}};










document.getElementById(
    "clear-last-import"
).onclick = function()
{{
    const panel =
        document.getElementById(
            "last-import"
        );

    const content =
        document.getElementById(
            "last-import-content"
        );

    if(content)
    {{
        content.innerHTML = "";
    }}

    if(panel)
    {{
        panel.classList.remove(
            "visible"
        );
    }}
}};










document.getElementById(
    "confirmimport"
).onclick = function()
{{
    window.orca.postMessage({{
        action:"preview_import",
        selected:Array.from(selectedInventoryIds)
    }});
}};

document.getElementById("execute-import-preview").onclick = function()
{{
    window.orca.postMessage({{
        action:"import_selected",
        selected:Array.from(selectedInventoryIds)
    }});
    document.getElementById("import-preview-panel").classList.remove("visible");
    document.getElementById("confirmimport").style.display = "none";
}};

document.getElementById("cancel-import-preview").onclick = function()
{{
    document.getElementById("import-preview-panel").classList.remove("visible");
}};



initializeInventoryColumnSettings();
applyInventoryColumnVisibility();
renderOrcaFilamentOptions();

renderIndexedProfileSummary();

renderUpdateTargetSpoolList();

validateSettings();

markSettingsSaved();


window.orca.postMessage({{
    action:"ready"
}});
if(document.getElementById("automatic_update_checks")?.checked && document.getElementById("update_channel")?.value !== "disabled")
{{ window.orca.postMessage({{action:"check_for_updates", channel:document.getElementById("update_channel").value, automatic:true}}); }}











</script>

</body>
</html>
"""







        def post_inventory_failure(
            self,
            operation,
            exception,
            log_result=None
        ):

            failure = (
                inventory_failure_information(
                    operation,
                    exception,
                    log_result=log_result
                )
            )

            self.post_message({
                "type":
                    "inventory_load_failed",

                "operation":
                    failure.get(
                        "operation",
                        "inventory_load"
                    ),

                "server":
                    failure.get(
                        "server",
                        "Not configured"
                    ),

                "message":
                    failure.get(
                        "message",
                        (
                            "The SpoolMan inventory "
                            "could not be loaded."
                        )
                    ),

                "error_category":
                    failure.get(
                        "error_category",
                        "unknown"
                    ),

                "error_label":
                    failure.get(
                        "error_label",
                        "Connection error"
                    ),

                "error_guidance":
                    failure.get(
                        "error_guidance",
                        ""
                    ),

                "log_available":
                    bool(
                        failure.get(
                            "log_available",
                            False
                        )
                    ),

                "log_path":
                    failure.get(
                        "log_path",
                        ""
                    )
            })











        def send_primary_profile_data(
            self,
            selected_spool_id=None
        ):

            self.post_message({
                "type":
                    "primary_profile_data",

                "spools":
                    primary_profile_selection_data(),

                "index_schema_version":
                    import_index_schema_version(
                        load_import_index()
                    ),

                "selected_spool_id":
                    (
                        str(
                            selected_spool_id
                        )
                        if selected_spool_id is not None
                        else None
                    )
            })
















        def send_inventory(self):

            spools = fetch_spools()

            rows = []
            base_url = normalize_spoolman_url(
                load_settings().get("spoolman_url", "")
            ).rstrip("/")

            for spool in spools:

                filament = spool["filament"]

                health = profile_health_for_spool(
                spool
                )

                rows.append({

                    "imported":
                        is_imported(
                            spool
                        ),

                    "health_status":
                        health.get(
                            "status",
                            "not_imported"
                        ),

                    "health_label":
                        health.get(
                            "label",
                            "Not imported"
                        ),

                    "health_message":
                        health.get(
                            "message",
                            ""
                        ),

                    "id":
                        spool["id"],
                    "spool_url":
                        base_url + "/?sel=spool:" + urllib.parse.quote(
                            str(spool["id"]),
                            safe=""
                        ),

                    "brand":
                        filament["vendor"]["name"],

                    "material":
                        filament["material"],

                    "color":
                        filament["name"],

                    "remaining":
                        round(
                            float(
                                spool["remaining_weight"]
                            )
                        )
                })

            self.post_message({
                "type":
                    "inventory",

                "rows":
                    rows
            })

            self.post_message({
                "type":
                    "inventory_load_succeeded"
            })


        def on_message(self, message):

            action = message.get(
                "action"
            )


            if action == "ready":

                # Refresh local Managed Orca Profiles data when the page opens.
                # This avoids relying on the snapshot embedded during UI creation.
                try:

                    self.send_primary_profile_data()

                except Exception as exc:

                    log_plugin_exception(
                        "initial_managed_profile_load",
                        exc
                    )

                try:

                    self.send_inventory()

                except Exception as exc:

                    log_result = (
                        log_plugin_exception(
                            "initial_inventory_load",
                            exc
                        )
                    )

                    self.post_inventory_failure(
                        "initial_inventory_load",
                        exc,
                        log_result=log_result
                    )

                    self.post_message({
                        "type":
                            "status",

                        "message":
                            (
                                "Inventory could not be loaded. "
                                "Open Settings and verify the "
                                "SpoolMan connection."
                            )
                    })

            elif action == "open_spool_in_external_browser":
                spool_id = str(message.get("spool_id", "") or "").strip()
                if not spool_id:
                    self.post_message({
                        "type": "external_spool_link_result",
                        "message": "The selected spool ID is invalid."
                    })
                else:
                    base_url = normalize_spoolman_url(
                        load_settings().get("spoolman_url", "")
                    ).rstrip("/")
                    spool_url = (
                        base_url
                        + "/?sel=spool:"
                        + urllib.parse.quote(spool_id, safe="")
                    )
                    try:
                        opened = bool(
                            webbrowser.open(
                                spool_url,
                                new=2,
                                autoraise=True
                            )
                        )
                    except Exception as exc:
                        opened = False
                        log_plugin_exception(
                            "open_spool_in_external_browser",
                            exc
                        )
                    self.post_message({
                        "type": "external_spool_link_result",
                        "message": (
                            "Spool " + spool_id +
                            " was opened in your default web browser."
                            if opened
                            else
                            "The external browser could not be opened. "
                            "Copy this URL into a browser:\n\n" + spool_url
                        )
                    })

            elif action == "refresh":

                try:

                    self.send_primary_profile_data()

                    self.send_inventory()

                except Exception as exc:

                    log_result = (
                        log_plugin_exception(
                            "refresh_inventory",
                            exc
                        )
                    )

                    self.post_inventory_failure(
                        "refresh_inventory",
                        exc,
                        log_result=log_result
                    )

            elif action == "save_settings":

                spoolman_url_validation = (
                    validate_spoolman_url(
                        message.get(
                            "spoolman_url",
                            ""
                        )
                    )
                )

                if not spoolman_url_validation.get(
                    "valid",
                    False
                ):

                    self.post_message({
                        "type":
                            "settings_save_failed",

                        "field":
                            "spoolman_url",

                        "message":
                            spoolman_url_validation.get(
                                "message",
                                (
                                    "The SpoolMan URL "
                                    "is invalid."
                                )
                            )
                    })

                    return

                normalized_spoolman_url = str(
                    spoolman_url_validation.get(
                        "normalized_url",
                        ""
                    )
                )

                orca_filament_dir = str(
                    message.get(
                        "orca_filament_dir",
                        ""
                    )
                    or ""
                ).strip()

                folder_validation = (
                    validate_orca_filament_directory(
                        orca_filament_dir,
                        require_existing=True
                    )
                )

                if not folder_validation.get(
                    "valid",
                    False
                ):

                    self.post_message({
                        "type":
                            "settings_save_failed",

                        "message":
                            folder_validation.get(
                                "message",
                                (
                                    "The Orca filament folder "
                                    "could not be validated."
                                )
                            )
                    })

                    return

                settings = load_settings()

                settings["spoolman_url"] = (
                    normalized_spoolman_url
                )

                settings["orca_filament_dir"] = str(
                    folder_validation.get(
                        "path"
                    )
                )

                settings["naming_template"] = (
                    message["naming_template"]
                )

                settings["gcode_template"] = (
                    message["gcode_template"]
                )

                settings["duplicate_behavior"] = (
                    message.get(
                        "duplicate_behavior",
                        "skip"
                    )
                )

                settings["inheritance_behavior"] = normalize_inheritance_behavior(
                    message.get("inheritance_behavior", "best_match")
                )

                requested_theme = str(
                    message.get(
                        "plugin_theme",
                        "orca_dark"
                    )
                )

                settings["plugin_theme"] = (
                    requested_theme
                    if requested_theme in {
                        "orca_dark",
                        "midnight",
                        "graphite",
                        "light"
                    }
                    else "orca_dark"
                )

                requested_web_tab = (
                    message.get(
                        "show_spoolman_web_tab",
                        True
                    )
                    is True
                )

                requested_importer_tab = (
                    message.get(
                        "show_spoolman_importer_tab",
                        True
                    )
                    is True
                )

                if not requested_web_tab and not requested_importer_tab:
                    self.post_message({
                        "type":
                            "settings_save_failed",
                        "field":
                            "tab_visibility",
                        "message":
                            (
                                "At least one SpoolMan tab must remain enabled. "
                                "Enable the SpoolMan Web tab or the Importer tab."
                            )
                    })
                    orca.host.ui.message(
                        "At least one SpoolMan tab must remain enabled."
                    )
                    return

                settings["show_spoolman_web_tab"] = requested_web_tab
                settings["show_spoolman_importer_tab"] = requested_importer_tab
                settings["inventory_visible_columns"] = normalize_inventory_columns(
                    message.get("inventory_visible_columns")
                )
                settings["low_filament_threshold"] = normalize_low_filament_threshold(
                    message.get("low_filament_threshold")
                )
                settings["update_channel"] = normalize_update_channel(message.get("update_channel"))
                settings["automatic_update_checks"] = message.get("automatic_update_checks", True) is True

                save_settings(
                    settings
                )

                orca.host.ui.message(
                    "SpoolMan settings saved successfully.\n\n"
                    "Restart OrcaSlicer to apply settings changes."
                )

                self.post_message({
                    "type":
                        "settings_saved",

                    "spoolman_url":
                        settings.get(
                            "spoolman_url",
                            ""
                        )
                })


            elif action == "check_for_updates":
                result = check_for_plugin_updates(message.get("channel"))
                self.post_message({"type": "update_check_result", **result})
            elif action == "open_project_url":
                target = str(message.get("target", "project") or "project")
                url = {
                    "project": GITHUB_PROJECT_URL,
                    "documentation": GITHUB_DOCUMENTATION_URL,
                    "bug_report": GITHUB_BUG_REPORT_URL,
                    "feature_request": GITHUB_FEATURE_REQUEST_URL,
                    "releases": GITHUB_RELEASES_URL,
                    "plugin_hub": ORCASLICER_PLUGIN_HUB_URL
                }.get(target, GITHUB_PROJECT_URL)
                try: webbrowser.open(url, new=2, autoraise=True)
                except Exception as exc: log_plugin_exception("open_project_url", exc)
            elif action == "scan_import_index":

                try:

                    report = (
                        build_import_index_scan_report()
                    )

                    report_text = (
                        format_import_index_scan_report(
                            report
                        )
                    )

                    self.post_message({
                        "type":
                            "maintenance_report",

                        "report_kind":
                            "scan",

                        "title":
                            "Import Index Scan",

                        "text":
                            report_text
                    })

                except Exception as exc:

                    log_result = (
                        log_plugin_exception(
                            "scan_import_index",
                            exc
                        )
                    )

                    orca.host.ui.message(
                        "The import index scan failed.\n\n"
                        +
                        str(
                            exc
                        )
                        +
                        exception_log_message_suffix(
                            log_result
                        )
                    )


            elif action == "preview_rebuilt_index":

                try:

                    proposed_index = (
                        build_proposed_import_index()
                    )

                    preview_text = (
                        format_proposed_import_index_preview(
                            proposed_index
                        )
                    )

                    self.post_message({
                        "type":
                            "maintenance_report",

                        "report_kind":
                            "preview",

                        "title":
                            "Preview Rebuilt Index",

                        "text":
                            preview_text
                    })

                except Exception as exc:

                    log_result = (
                        log_plugin_exception(
                            "preview_rebuilt_index",
                            exc
                        )
                    )

                    orca.host.ui.message(
                        "The rebuilt-index preview failed.\n\n"
                        +
                        str(
                            exc
                        )
                        +
                        exception_log_message_suffix(
                            log_result
                        )
                    )


            elif action in {"save_field_mappings", "reset_field_mappings"}:
                settings = load_settings()
                if action == "reset_field_mappings":
                    mappings = dict(RECOMMENDED_FIELD_MAPPINGS)
                else:
                    requested = message.get("field_mappings", {})
                    mappings = {
                        key: str(requested.get(key, "") or "").strip()
                        for key in RECOMMENDED_FIELD_MAPPINGS
                    }
                settings["field_mappings"] = mappings
                save_settings(settings)
                self.post_message({
                    "type": "field_mappings_saved",
                    "field_mappings": mappings,
                    "reset": action == "reset_field_mappings"
                })

            elif action == "discover_spoolman_fields":
                try:
                    discovery = build_spoolman_field_discovery()
                    self.post_message({
                        "type": "spoolman_field_discovery",
                        **discovery
                    })
                except Exception as exc:
                    log_plugin_exception("discover_spoolman_fields", exc)
                    self.post_message({
                        "type": "spoolman_field_discovery",
                        "spool_count": 0,
                        "built_in_count": 0,
                        "custom_count": 0,
                        "fields": [],
                        "date_acquired_found": False
                    })
                    orca.host.ui.message(
                        "SpoolMan field discovery failed.\n\n" + str(exc)
                    )

            elif action == "test_spoolman_connection":

                connection_test_success = False
                connection_test_server = ""
                connection_test_url_source = ""

                try:

                    requested_url = (
                        message.get(
                            "spoolman_url"
                        )
                    )

                    result = (
                        test_spoolman_connection(
                            requested_url=requested_url
                        )
                    )

                    connection_test_success = bool(
                        result.get(
                            "success",
                            False
                        )
                    )

                    connection_test_server = str(
                        result.get(
                            "server",
                            ""
                        )
                        or ""
                    )

                    connection_test_url_source = str(
                        result.get(
                            "url_source",
                            ""
                        )
                        or ""
                    )

                    report_text = (
                        format_spoolman_connection_test(
                            result
                        )
                    )

                    self.post_message({
                        "type":
                            "maintenance_report",

                        "report_kind":
                            "spoolman_connection_test",

                        "title":
                            "SpoolMan Connection Test",

                        "text":
                            report_text,

                        "health_status":
                            (
                                "healthy"
                                if connection_test_success
                                else "attention_needed"
                            ),

                        "health_label":
                            (
                                "Connection successful"
                                if connection_test_success
                                else "Connection failed"
                            )
                    })

                except Exception as exc:

                    log_result = (
                        log_plugin_exception(
                            "test_spoolman_connection_action",
                            exc
                        )
                    )

                    orca.host.ui.message(
                        "The SpoolMan connection test "
                        "could not be completed.\n\n"
                        +
                        sanitized_log_text(
                            exc
                        )
                        +
                        exception_log_message_suffix(
                            log_result
                        )
                    )

                finally:

                    self.post_message({
                        "type":
                            "spoolman_connection_test_complete",

                        "success":
                            connection_test_success,

                        "server":
                            connection_test_server,

                        "url_source":
                            connection_test_url_source
                    })


            elif action == "export_diagnostic_bundle":

                export_success = False
                bundle_path = ""

                try:
                    result = create_diagnostic_export_bundle(
                        include_error_logs=bool(
                            message.get("include_error_logs", False)
                        )
                    )
                    export_success = bool(result.get("success", False))
                    bundle_path = str(result.get("bundle_path", ""))

                    orca.host.ui.message(
                        result.get("message", "Diagnostic bundle created.") +
                        "\n\nBundle file:\n" + bundle_path +
                        "\n\nIncluded files:\n" +
                        "\n".join(result.get("included_files", []))
                    )

                except Exception as exc:
                    log_result = log_plugin_exception(
                        "export_diagnostic_bundle",
                        exc
                    )
                    orca.host.ui.message(
                        "The diagnostic export bundle could not be created.\n\n" +
                        sanitized_log_text(exc) +
                        exception_log_message_suffix(log_result)
                    )

                finally:
                    self.post_message({
                        "type": "diagnostic_export_complete",
                        "success": export_success,
                        "bundle_path": bundle_path
                    })

            elif action == "inspect_local_preset_bundles":

                discovery = local_preset_bundle_information()
                self.post_message({
                    "type": "local_preset_bundle_discovery",
                    "bundle_ids": discovery.get("bundle_ids", [])
                })
                self.post_message({
                    "type": "maintenance_report",
                    "report_kind": "local_preset_bundles",
                    "title": "Local Preset Bundle Discovery",
                    "text": format_local_preset_bundle_report(discovery),
                    "health_status": (
                        "healthy"
                        if discovery.get("available", False) and not discovery.get("error")
                        else "attention_needed"
                    ),
                    "health_label": (
                        "Bundle reload API available"
                        if discovery.get("available", False) and not discovery.get("error")
                        else "Bundle reload unavailable"
                    )
                })

            elif action == "reload_local_preset_bundle":

                result = reload_local_preset_bundle(message.get("bundle_id", ""))
                self.post_message({
                    "type": "local_preset_bundle_reload_complete",
                    "success": bool(result.get("success", False))
                })
                self.post_message({
                    "type": "maintenance_report",
                    "report_kind": "local_preset_bundle_reload",
                    "title": "Local Preset Bundle Reload Test",
                    "text": str(result.get("message", "")),
                    "health_status": "healthy" if result.get("success") else "attention_needed",
                    "health_label": "Bundle reloaded" if result.get("success") else "Reload failed"
                })

            elif action == "generate_plugin_diagnostics":

                try:

                    diagnostic = (
                        build_plugin_diagnostic_data()
                    )

                    diagnostic_health = (
                        evaluate_plugin_diagnostic_health(
                            diagnostic
                        )
                    )

                    report_text = (
                        format_plugin_diagnostic_report(
                            diagnostic
                        )
                    )

                    self.post_message({
                        "type":
                            "maintenance_report",

                        "report_kind":
                            "plugin_diagnostics",

                        "title":
                            "Plugin Diagnostic Report",

                        "text":
                            report_text,

                        "health_status":
                            diagnostic_health.get(
                                "status",
                                "unknown"
                            ),

                        "health_label":
                            diagnostic_health.get(
                                "label",
                                "Unknown"
                            )
                    })

                except Exception as exc:

                    log_result = (
                        log_plugin_exception(
                            "generate_plugin_diagnostics",
                            exc
                        )
                    )

                    orca.host.ui.message(
                        "The plugin diagnostic report "
                        "could not be generated.\n\n"
                        +
                        str(
                            exc
                        )
                        +
                        exception_log_message_suffix(
                            log_result
                        )
                    )


            elif action == "view_plugin_error_log_location":

                log_information = (
                    plugin_error_log_information()
                )

                message_lines = [
                    "SpoolMan Importer Diagnostic Error Logs",
                    "",
                    "Active log:",
                    str(
                        log_information.get(
                            "log_path",
                            PLUGIN_ERROR_LOG_FILE
                        )
                    ),
                    (
                        "Exists: "
                        +
                        (
                            "Yes"
                            if log_information.get(
                                "exists",
                                False
                            )
                            else "No"
                        )
                    ),
                    (
                        "File size: "
                        +
                        str(
                            log_information.get(
                                "size",
                                0
                            )
                        )
                        +
                        " bytes"
                    ),
                    (
                        "Maximum active-log size: "
                        +
                        str(
                            log_information.get(
                                "maximum_size",
                                0
                            )
                        )
                        +
                        " bytes"
                    )
                ]

                modified_at = str(
                    log_information.get(
                        "modified_at",
                        ""
                    )
                    or ""
                ).strip()

                if modified_at:

                    message_lines.append(
                        "Last modified: "
                        +
                        modified_at
                    )

                message_lines.extend([
                    "",
                    "Previous rotated log:",
                    str(
                        log_information.get(
                            "previous_log_path",
                            PLUGIN_PREVIOUS_ERROR_LOG_FILE
                        )
                    ),
                    (
                        "Previous log exists: "
                        +
                        (
                            "Yes"
                            if log_information.get(
                                "previous_exists",
                                False
                            )
                            else "No"
                        )
                    ),
                    (
                        "Previous log size: "
                        +
                        str(
                            log_information.get(
                                "previous_size",
                                0
                            )
                        )
                        +
                        " bytes"
                    )
                ])

                previous_modified_at = str(
                    log_information.get(
                        "previous_modified_at",
                        ""
                    )
                    or ""
                ).strip()

                if previous_modified_at:

                    message_lines.append(
                        "Previous log last modified: "
                        +
                        previous_modified_at
                    )

                message_lines.extend([
                    "",
                    str(
                        log_information.get(
                            "message",
                            ""
                        )
                    ),
                    "",
                    (
                        "The diagnostic logs may contain local "
                        "file paths and exception details."
                    )
                ])

                orca.host.ui.message(
                    "\n".join(
                        message_lines
                    )
                )


            elif action == "clear_plugin_error_log":

                result = (
                    clear_plugin_error_log()
                )

                if result.get(
                    "success",
                    False
                ):

                    orca.host.ui.message(
                        result.get(
                            "message",
                            (
                                "The diagnostic error log "
                                "was cleared."
                            )
                        )
                    )

                    self.post_message({
                        "type":
                            "plugin_error_log_cleared"
                    })

                else:

                    orca.host.ui.message(
                        "The diagnostic error log was not "
                        "cleared.\n\n"
                        +
                        result.get(
                            "message",
                            "Unknown error-log cleanup error."
                        )
                    )

                    self.post_message({
                        "type":
                            "plugin_error_log_clear_failed"
                    })


            elif action == "detect_orca_profiles":

                try:

                    detection = (
                        detect_orca_filament_directory()
                    )

                    report_text = (
                        format_orca_profile_detection_report(
                            detection
                        )
                    )

                    self.post_message({
                        "type":
                            "maintenance_report",

                        "report_kind":
                            "orca_profile_detection",

                        "title":
                            "Orca Profile Folder Detection",

                        "text":
                            report_text
                    })

                except Exception as exc:

                    log_result = (
                        log_plugin_exception(
                            "detect_orca_profiles",
                            exc
                        )
                    )

                    orca.host.ui.message(
                        "Orca profile detection failed.\n\n"
                        +
                        str(
                            exc
                        )
                        +
                        exception_log_message_suffix(
                            log_result
                        )
                    )


            elif action == "create_full_backup":
                try:
                    result = create_full_backup_bundle(reason="manual")
                    if result.get("success", False):
                        orca.host.ui.message(result.get("message", "Full backup created.") + "\n\nBackup file:\n" + result.get("bundle_path", "") + "\n\nPresets: " + str(result.get("preset_count", 0)))
                    else:
                        orca.host.ui.message(result.get("message", "The full backup could not be created."))
                except Exception as exc:
                    log_result = log_plugin_exception("create_full_backup", exc)
                    orca.host.ui.message("The full backup could not be created.\n\n" + sanitized_log_text(exc) + exception_log_message_suffix(log_result))

            elif action == "view_full_backups":
                backups = full_backup_information()
                valid_count = len([backup for backup in backups if backup.get("valid", False)])
                self.post_message({"type": "maintenance_report", "report_kind": "full_backups", "title": "Full Backups", "text": format_full_backup_report(backups), "health_status": "healthy" if valid_count else "attention_needed", "health_label": "Valid full backup available" if valid_count else "No valid full backup"})

            elif action == "restore_latest_full_backup":
                try:
                    result = restore_latest_full_backup()
                    if result.get("success", False):
                        orca.host.ui.message(result.get("message", "Full backup restored.") + "\n\nRestored archive:\n" + result.get("backup_path", "") + "\n\nPre-restore safety backup:\n" + result.get("safety_backup_path", "") + "\n\nPresets restored: " + str(result.get("preset_count", 0)))
                    else:
                        orca.host.ui.message(result.get("message", "The full backup could not be restored."))
                except Exception as exc:
                    log_result = log_plugin_exception("restore_latest_full_backup", exc)
                    orca.host.ui.message("The full backup could not be restored.\n\n" + sanitized_log_text(exc) + exception_log_message_suffix(log_result))

            elif action == "view_preset_backups":

                backups = preset_backup_information()
                self.post_message({
                    "type": "maintenance_report",
                    "report_kind": "preset_backups",
                    "title": "Preset Backups",
                    "text": format_preset_backup_report(backups),
                    "health_status": "healthy" if backups else "attention_needed",
                    "health_label": "Backups available" if backups else "No backups available"
                })

            elif action == "restore_latest_preset_backup":

                result = restore_latest_preset_backup()
                if result.get("success", False):
                    orca.host.ui.message(
                        result.get("message", "Preset backup restored.") +
                        "\n\nRestored file:\n" + result.get("restored_path", "")
                    )
                    self.send_inventory()
                    self.send_primary_profile_data()
                else:
                    orca.host.ui.message(result.get("message", "The preset backup could not be restored."))

            elif action == "view_import_index_backups":

                backups = import_index_backup_information()
                valid_count = len([backup for backup in backups if backup.get("valid", False)])
                self.post_message({
                    "type": "maintenance_report",
                    "report_kind": "index_backups",
                    "title": "Import Index Backups",
                    "text": format_import_index_backup_report(backups),
                    "health_status": "healthy" if valid_count else "attention_needed",
                    "health_label": "Valid backups available" if valid_count else "No valid backups available"
                })

            elif action == "restore_latest_index_backup":

                result = restore_latest_valid_import_index_backup()
                if result.get("success", False):
                    orca.host.ui.message(
                        result.get("message", "Import index restored.") +
                        "\n\nRestored backup:\n" + result.get("restored_backup_path", "") +
                        "\n\nSpool IDs: " + str(result.get("spool_count", 0))
                    )
                    self.send_primary_profile_data()
                    self.send_inventory()
                else:
                    orca.host.ui.message(result.get("message", "The import index backup could not be restored."))

            elif action == "backup_import_index":

                result = backup_import_index()

                if result.get(
                    "success",
                    False
                ):

                    backup_path = result.get(
                        "backup_path"
                    )

                    orca.host.ui.message(
                        "Import index backup completed.\n\n"
                        "Backup file:\n"
                        +
                        str(
                            backup_path
                        )
                        +
                        "\n\n"
                        "The active import index was not changed."
                    )

                else:

                    orca.host.ui.message(
                        result.get(
                            "message",
                            "The import index backup failed."
                        )
                    )


            elif action == "rebuild_import_index":

                result = rebuild_import_index()

                if result.get(
                    "success",
                    False
                ):

                    message_lines = [
                        "Import index rebuild completed.",
                        "",
                        (
                            "Schema version: "
                            +
                            str(
                                IMPORT_INDEX_SCHEMA_VERSION
                            )
                        ),
                        (
                            "Spool IDs: "
                            +
                            str(
                                result.get(
                                    "spool_count",
                                    0
                                )
                            )
                        ),
                        (
                            "Profiles: "
                            +
                            str(
                                result.get(
                                    "profile_count",
                                    0
                                )
                            )
                        )
                    ]

                    backup_path = result.get(
                        "backup_path"
                    )

                    if backup_path is not None:

                        message_lines.extend([
                            "",
                            "Previous index backup:",
                            str(
                                backup_path
                            )
                        ])

                    warnings = result.get(
                        "warnings",
                        []
                    )

                    if warnings:

                        message_lines.extend([
                            "",
                            (
                                "Warnings: "
                                +
                                str(
                                    len(
                                        warnings
                                    )
                                )
                            )
                        ])

                        for warning in warnings:

                            message_lines.append(
                                "• "
                                +
                                str(
                                    warning
                                )
                            )

                    message_lines.extend([
                        "",
                        (
                            "No Orca preset files "
                            "were modified."
                        )
                    ])

                    orca.host.ui.message(
                        "\n".join(
                            message_lines
                        )
                    )

                    self.send_inventory()

                else:

                    orca.host.ui.message(
                        "The import index was not rebuilt.\n\n"
                        +
                        result.get(
                            "message",
                            "Unknown rebuild error."
                        )
                    )


            elif action == "preview_missing_index_cleanup":

                try:

                    preview = (
                        build_missing_index_cleanup_preview()
                    )

                    preview_text = (
                        format_missing_index_cleanup_preview(
                            preview
                        )
                    )

                    self.post_message({
                        "type":
                            "maintenance_report",

                        "report_kind":
                            "missing_index_cleanup_preview",

                        "title":
                            "Preview Missing-Entry Cleanup",

                        "text":
                            preview_text
                    })

                except Exception as exc:

                    log_result = (
                        log_plugin_exception(
                            "preview_missing_index_cleanup",
                            exc
                        )
                    )

                    orca.host.ui.message(
                        "The missing-entry cleanup preview "
                        "failed.\n\n"
                        +
                        str(
                            exc
                        )
                        +
                        exception_log_message_suffix(
                            log_result
                        )
                    )


            elif action == "remove_all_missing_index_profiles":

                result = (
                    remove_all_confirmed_missing_index_profiles()
                )

                if result.get(
                    "success",
                    False
                ):

                    message_lines = [
                        "Bulk missing-entry cleanup completed.",
                        "",
                        (
                            "Removed profiles: "
                            +
                            str(
                                result.get(
                                    "removed_profile_count",
                                    0
                                )
                            )
                        ),
                        (
                            "Affected spool IDs: "
                            +
                            str(
                                result.get(
                                    "affected_spool_count",
                                    0
                                )
                            )
                        ),
                        (
                            "Removed empty spool entries: "
                            +
                            str(
                                result.get(
                                    "removed_spool_count",
                                    0
                                )
                            )
                        )
                    ]

                    removed_entries = result.get(
                        "removed_entries",
                        []
                    )

                    if not isinstance(
                        removed_entries,
                        list
                    ):

                        removed_entries = []

                    remaining_index = (
                        load_import_index()
                    )

                    remaining_spools = (
                        remaining_index.get(
                            "spools",
                            {}
                        )
                    )

                    if not isinstance(
                        remaining_spools,
                        dict
                    ):

                        remaining_spools = {}

                    if removed_entries:

                        message_lines.extend([
                            "",
                            "Removed index profiles:"
                        ])

                        for entry in removed_entries:

                            message_lines.append(
                                "  Spool "
                                +
                                str(
                                    entry.get(
                                        "spool_id",
                                        ""
                                    )
                                )
                                +
                                ": "
                                +
                                str(
                                    entry.get(
                                        "preset_file",
                                        ""
                                    )
                                )
                            )

                    if not remaining_spools:

                        message_lines.extend([
                            "",
                            (
                                "The import index is now empty because "
                                "no tracked profiles remain."
                            ),
                            (
                                "Future imports will create new index "
                                "entries normally."
                            )
                        ])

                    backup_path = result.get(
                        "backup_path"
                    )

                    if backup_path is not None:

                        message_lines.extend([
                            "",
                            "Previous index backup:",
                            str(
                                backup_path
                            )
                        ])

                    message_lines.extend([
                        "",
                        (
                            "Only confirmed-missing import-index "
                            "entries were removed."
                        ),
                        (
                            "No Orca preset file was deleted, "
                            "renamed, moved, or rewritten."
                        )
                    ])

                    orca.host.ui.message(
                        "\n".join(
                            message_lines
                        )
                    )

                    self.send_inventory()

                    self.send_primary_profile_data()

                    self.post_message({
                        "type":
                            "bulk_missing_cleanup_complete"
                    })

                else:

                    orca.host.ui.message(
                        "Bulk missing-entry cleanup was not "
                        "performed.\n\n"
                        +
                        result.get(
                            "message",
                            "Unknown bulk-cleanup error."
                        )
                    )

                    self.send_inventory()

                    self.send_primary_profile_data()

                    self.post_message({
                        "type":
                            "bulk_missing_cleanup_failed"
                    })

            elif action == "apply_selective_profile_update":

                try:
                    selected_fields = message.get("fields", [])
                    result = update_selected_managed_fields(
                        fetch_spools(),
                        selected_fields
                    )
                    self.post_message({
                        "type": "maintenance_report",
                        "report_kind": "selective_profile_update",
                        "title": "Selective Profile Update",
                        "text": format_selective_update_report(result),
                        "health_status": "healthy" if not result.get("failed") else "attention_needed",
                        "health_label": str(len(result.get("updated", []))) + " profile(s) updated"
                    })
                    self.send_primary_profile_data()
                    self.send_inventory()
                except Exception as exc:
                    log_result = log_plugin_exception("apply_selective_profile_update", exc)
                    self.post_message({
                        "type": "maintenance_report",
                        "report_kind": "selective_profile_update",
                        "title": "Selective Profile Update",
                        "text": "The selective update failed.\n\n" + sanitized_log_text(exc) + exception_log_message_suffix(log_result),
                        "health_status": "attention_needed",
                        "health_label": "Update failed"
                    })

            elif action == "preview_profile_synchronization":

                try:
                    preview = build_profile_synchronization_preview(
                        fetch_spools()
                    )
                    counts = preview.get("counts", {})
                    attention_count = sum(
                        value
                        for key, value in counts.items()
                        if key != "up_to_date"
                    )
                    self.post_message({
                        "type": "maintenance_report",
                        "report_kind": "profile_synchronization",
                        "title": "Profile Synchronization Preview",
                        "text": format_profile_synchronization_preview(preview),
                        "health_status": "healthy" if attention_count == 0 else "attention_needed",
                        "health_label": "All profiles are up to date" if attention_count == 0 else str(attention_count) + " profile(s) need review"
                    })
                except Exception as exc:
                    log_result = log_plugin_exception(
                        "preview_profile_synchronization",
                        exc
                    )
                    orca.host.ui.message(
                        "The synchronization preview could not be completed.\n\n" +
                        sanitized_log_text(exc) +
                        exception_log_message_suffix(log_result)
                    )
                    self.post_message({
                        "type": "maintenance_report",
                        "report_kind": "profile_synchronization",
                        "title": "Profile Synchronization Preview",
                        "text": "The synchronization preview failed.\n\n" + sanitized_log_text(exc),
                        "health_status": "attention_needed",
                        "health_label": "Preview failed"
                    })

            elif action == "refresh_indexed_profiles":

                selected_spool_id = str(
                    message.get(
                        "selected_spool_id",
                        ""
                    )
                    or ""
                ).strip()

                try:

                    # This panel is based entirely on local preset and index
                    # files, so update it before attempting a network refresh.
                    self.send_primary_profile_data(
                        (
                            selected_spool_id
                            if selected_spool_id
                            else None
                        )
                    )

                    self.post_message({
                        "type":
                            "indexed_profiles_refreshed"
                    })

                    try:

                        self.send_inventory()

                    except Exception as inventory_exc:

                        inventory_log_result = (
                            log_plugin_exception(
                                "refresh_inventory_after_managed_profiles",
                                inventory_exc
                            )
                        )

                        self.post_inventory_failure(
                            "refresh_inventory_after_managed_profiles",
                            inventory_exc,
                            log_result=inventory_log_result
                        )

                except Exception as exc:

                    log_result = (
                        log_plugin_exception(
                            "refresh_indexed_profiles",
                            exc,
                            context={
                                "selected_spool_id":
                                    selected_spool_id
                            }
                        )
                    )

                    self.post_inventory_failure(
                        "refresh_indexed_profiles",
                        exc,
                        log_result=log_result
                    )

                    self.post_message({
                        "type":
                            "indexed_profiles_refresh_failed",

                        "message":
                            (
                                "Indexed Profiles could not "
                                "be refreshed.\n\n"
                                +
                                str(
                                    exc
                                )
                                +
                                exception_log_message_suffix(
                                    log_result
                                )
                            )
                    })


            elif action == "relink_moved_index_profile":

                spool_id = str(
                    message.get(
                        "spool_id",
                        ""
                    )
                    or ""
                ).strip()

                profile_identifier = str(
                    message.get(
                        "profile_identifier",
                        ""
                    )
                    or ""
                ).strip()

                result = (
                    relink_moved_index_profile(
                        spool_id,
                        profile_identifier
                    )
                )

                if result.get(
                    "success",
                    False
                ):

                    message_lines = [
                        "Moved preset relinked.",
                        "",
                        (
                            "Spool ID: "
                            +
                            str(
                                result.get(
                                    "spool_id",
                                    ""
                                )
                            )
                        ),
                        (
                            "Previous indexed file: "
                            +
                            str(
                                result.get(
                                    "old_preset_file",
                                    ""
                                )
                            )
                        ),
                        (
                            "Current preset file: "
                            +
                            str(
                                result.get(
                                    "new_preset_file",
                                    ""
                                )
                            )
                        ),
                        (
                            "Current preset name: "
                            +
                            str(
                                result.get(
                                    "new_preset_name",
                                    ""
                                )
                            )
                        )
                    ]

                    if result.get(
                        "primary_preserved",
                        False
                    ):

                        message_lines.extend([
                            "",
                            (
                                "The profile remains the default "
                                "update target."
                            )
                        ])

                    backup_path = (
                        result.get(
                            "backup_path"
                        )
                    )

                    if backup_path is not None:

                        message_lines.extend([
                            "",
                            "Previous index backup:",
                            str(
                                backup_path
                            )
                        ])

                    message_lines.extend([
                        "",
                        (
                            "Only the import index was updated."
                        ),
                        (
                            "No Orca preset file was renamed, "
                            "rewritten, moved, or deleted."
                        )
                    ])

                    orca.host.ui.message(
                        "\n".join(
                            message_lines
                        )
                    )

                    self.send_inventory()

                    self.send_primary_profile_data(
                        spool_id
                    )

                else:

                    orca.host.ui.message(
                        "The moved preset was not relinked.\n\n"
                        +
                        result.get(
                            "message",
                            "Unknown relink error."
                        )
                    )

                    self.send_primary_profile_data(
                        spool_id
                    )


            elif action == "remove_missing_index_profile":

                spool_id = str(
                    message.get(
                        "spool_id",
                        ""
                    )
                    or ""
                ).strip()

                profile_identifier = str(
                    message.get(
                        "profile_identifier",
                        ""
                    )
                    or ""
                ).strip()

                result = (
                    remove_missing_index_profile(
                        spool_id,
                        profile_identifier
                    )
                )

                if result.get(
                    "success",
                    False
                ):

                    message_lines = [
                        "Missing index entry removed.",
                        "",
                        (
                            "Spool ID: "
                            +
                            str(
                                result.get(
                                    "spool_id",
                                    ""
                                )
                            )
                        ),
                        (
                            "Preset file: "
                            +
                            str(
                                result.get(
                                    "preset_file",
                                    ""
                                )
                            )
                        ),
                        (
                            "Remaining profiles: "
                            +
                            str(
                                result.get(
                                    "remaining_profile_count",
                                    0
                                )
                            )
                        )
                    ]

                    backup_path = result.get(
                        "backup_path"
                    )

                    if backup_path is not None:

                        message_lines.extend([
                            "",
                            "Previous index backup:",
                            str(
                                backup_path
                            )
                        ])

                    if result.get(
                        "spool_entry_removed",
                        False
                    ):

                        message_lines.extend([
                            "",
                            (
                                "The spool entry was removed because "
                                "no indexed profiles remain."
                            )
                        ])

                    elif (
                        result.get(
                            "removed_was_primary",
                            False
                        )
                        and
                        result.get(
                            "remaining_profile_count",
                            0
                        ) > 1
                    ):

                        message_lines.extend([
                            "",
                            (
                                "The removed profile was the default "
                                "update target. Select a new target "
                                "before using Overwrite Existing."
                            )
                        ])

                    message_lines.extend([
                        "",
                        "No Orca preset file was deleted or modified."
                    ])

                    orca.host.ui.message(
                        "\n".join(
                            message_lines
                        )
                    )

                    self.send_inventory()

                    self.send_primary_profile_data(
                        spool_id
                    )

                else:

                    orca.host.ui.message(
                        "The missing index entry was not removed.\n\n"
                        +
                        result.get(
                            "message",
                            "Unknown index cleanup error."
                        )
                    )


            elif action == "set_primary_profile":

                spool_id = message.get(
                    "spool_id",
                    ""
                )

                profile_identifier = message.get(
                    "profile_identifier",
                    ""
                )

                index_data = load_import_index()

                selection_validation = (
                    validate_primary_profile_selection(
                        index_data,
                        spool_id,
                        profile_identifier
                    )
                )

                if not selection_validation.get(
                    "valid",
                    False
                ):

                    orca.host.ui.message(
                        "The primary profile was not changed.\n\n"
                        +
                        selection_validation.get(
                            "message",
                            (
                                "The selected primary profile "
                                "is invalid."
                            )
                        )
                    )

                    return

                backup_result = backup_import_index()

                if (
                    IMPORT_INDEX_FILE.exists()
                    and not backup_result.get(
                        "success",
                        False
                    )
                ):

                    orca.host.ui.message(
                        "The primary profile was not changed.\n\n"
                        "The current import index could not "
                        "be backed up."
                    )

                    return

                result = set_primary_profile(
                    spool_id,
                    profile_identifier
                )

                if result.get(
                    "success",
                    False
                ):

                    message_lines = [
                        "Primary profile updated.",
                        "",
                        (
                            "Spool ID: "
                            +
                            str(
                                result.get(
                                    "spool_id",
                                    ""
                                )
                            )
                        ),
                        (
                            "Profile: "
                            +
                            str(
                                result.get(
                                    "preset_name",
                                    ""
                                )
                            )
                        ),
                        (
                            "File: "
                            +
                            str(
                                result.get(
                                    "preset_file",
                                    ""
                                )
                            )
                        )
                    ]

                    backup_path = result.get(
                        "backup_path"
                    )

                    if backup_path is None:

                        backup_path = backup_result.get(
                            "backup_path"
                        )

                    if backup_path is not None:

                        message_lines.extend([
                            "",
                            "Previous index backup:",
                            str(
                                backup_path
                            )
                        ])

                    orca.host.ui.message(
                        "\n".join(
                            message_lines
                        )
                    )

                    self.send_inventory()
                    
                    self.send_primary_profile_data(
                        spool_id
                    )

                else:

                    orca.host.ui.message(
                        "The primary profile was not changed.\n\n"
                        +
                        result.get(
                            "message",
                            "Unknown selection error."
                        )
                    )


            elif action == "preview_import":

                selected_ids = set(message.get("selected", []))
                selected_spools = [
                    spool
                    for spool in fetch_spools()
                    if str(spool["id"]) in selected_ids
                ]
                preview = build_import_preview(selected_spools)
                self.post_message({
                    "type": "import_preview",
                    "count": preview.get("count", 0),
                    "duplicate_mode": preview.get("duplicate_mode", "skip"),
                    "items": preview.get("items", [])
                })

            elif action == "confirm_import":

                selected_ids = set(
                    message.get(
                        "selected",
                        []
                    )
                )

                names = []

                for spool in fetch_spools():

                    if str(spool["id"]) in selected_ids:

                        names.append(
                            build_preset_name(
                                spool,
                                load_settings()
                            )
                        )

                self.post_message({
                    "type":
                        "import_summary",
                    "count":
                        len(names),
                    "names":
                        names,
                    "duplicate_mode":
                        load_settings().get(
                            "duplicate_behavior",
                            "skip"
                        )
                })


            elif action == "queue_update":

                selected_ids = set(
                    message.get(
                        "selected",
                        []
                    )
                )

                names = []

                for spool in fetch_spools():

                    if str(spool["id"]) in selected_ids:

                        names.append(
                            build_preset_name(
                                spool,
                                load_settings()
                            )
                        )

                self.post_message({
                    "type":
                        "import_summary",
                    "count":
                        len(names),
                    "names":
                        names,
                    "duplicate_mode":
                        load_settings().get(
                            "duplicate_behavior",
                            "skip"
                        )
                })


            elif action == "import_selected":

                selected_ids = set(
                    message.get(
                        "selected",
                        []
                    )
                )

                selected_spools = []

                for spool in fetch_spools():

                    if str(spool["id"]) in selected_ids:

                        selected_spools.append(
                            spool
                        )

                result = import_spools(
                    selected_spools
                )

                written = result["written"]

                created = result.get(
                    "created",
                    []
                )

                updated = result.get(
                    "updated",
                    []
                )
                
                skipped = result["skipped"]

                failed = result.get(
                    "failed",
                    []
                )

                self.post_message({
                    "type":
                        "import_complete",

                    "written":
                        written,

                    "created":
                        created,

                    "updated":
                        updated,

                    "skipped":
                        skipped,

                    "failed":
                        failed
                })

class SpoolManSettingsCapability(
    orca.script.ScriptPluginCapabilityBase
):

    def get_name(self):
        return "SpoolMan Settings - Restore Tabs"

    def execute(self):

        settings = load_settings()

        settings["show_spoolman_web_tab"] = True
        settings["show_spoolman_importer_tab"] = True

        save_settings(settings)

        orca.host.ui.message(
            "Both SpoolMan tabs have been enabled.\n\n"
            "Restart OrcaSlicer to display them."
        )

        return orca.ExecutionResult.success(
            "SpoolMan tabs restored"
        )

@orca.plugin
class SpoolManPlugin(
    orca.base
):

    def register_capabilities(self):

        # Always available from OrcaSlicer's plugin window, even when page tabs
        # are hidden, so users can recover tab visibility.
        orca.register_capability(
            SpoolManSettingsCapability
        )

        settings = load_settings()

        spoolman_url = str(
            settings.get(
                "spoolman_url",
                ""
            )
        ).strip()

        if PAGES_BASE is not None:

            if (
                spoolman_url
                and settings.get(
                    "show_spoolman_web_tab",
                    True
                )
            ):
                orca.register_capability(
                    SpoolManWebPageCapability
                )

            if settings.get(
                "show_spoolman_importer_tab",
                True
            ):
                orca.register_capability(
                    SpoolManPageCapability
                )