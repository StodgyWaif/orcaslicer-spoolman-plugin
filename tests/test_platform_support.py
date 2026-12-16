import ast
import os
import platform
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
tree = ast.parse((ROOT / "spoolman_plugin_any.py").read_text(encoding="utf-8"))
functions = [n for n in tree.body if isinstance(n, ast.FunctionDef)
             and n.name in ("default_orca_config_dir", "github_release_asset_url")]
ns = {"os": os, "platform": platform, "Path": Path,
      "PLUGIN_DIR": Path("/tmp/orca/config/OrcaSlicer/orca_plugins/test")}
exec(compile(ast.Module(body=functions, type_ignores=[]), "plugin functions", "exec"), ns)

class PlatformTests(unittest.TestCase):
    def test_installed_plugin_path(self):
        with patch.object(platform, "system", return_value="Linux"), patch.dict(os.environ, {}, clear=True):
            self.assertEqual(ns["default_orca_config_dir"](), Path("/tmp/orca/config/OrcaSlicer"))

    def test_fallbacks(self):
        with tempfile.TemporaryDirectory() as temp:
            home = Path(temp)
            with patch.dict(ns, {"PLUGIN_DIR": home / "external"}), patch.object(Path, "home", return_value=home):
                with patch.object(platform, "system", return_value="Linux"), patch.dict(os.environ, {"XDG_CONFIG_HOME": str(home / "xdg")}, clear=True):
                    self.assertEqual(ns["default_orca_config_dir"](), home / "xdg/OrcaSlicer")
                with patch.object(platform, "system", return_value="Linux"), patch.dict(os.environ, {}, clear=True):
                    self.assertEqual(ns["default_orca_config_dir"](), home / ".config/OrcaSlicer")
                    flatpak = home / ".var/app/com.orcaslicer.OrcaSlicer/config/OrcaSlicer"
                    flatpak.mkdir(parents=True)
                    self.assertEqual(ns["default_orca_config_dir"](), flatpak)
                with patch.object(platform, "system", return_value="Darwin"), patch.dict(os.environ, {}, clear=True):
                    self.assertEqual(ns["default_orca_config_dir"](), home / "Library/Application Support/OrcaSlicer")
                with patch.object(platform, "system", return_value="Windows"), patch.dict(os.environ, {"APPDATA": str(home / "Roaming")}, clear=True):
                    self.assertEqual(ns["default_orca_config_dir"](), home / "Roaming/OrcaSlicer")

    def test_release_assets(self):
        fn = ns["github_release_asset_url"]
        self.assertEqual(fn({"assets": [{"name": "spoolman_plugin_any.py", "browser_download_url": "any"}, {"name": "spoolman_plugin_win_x86_64.py", "browser_download_url": "old"}]}), "any")
        self.assertEqual(fn({"assets": [{"name": "spoolman_plugin_win_x86_64.py", "browser_download_url": "old"}]}), "old")

if __name__ == "__main__":
    unittest.main()
