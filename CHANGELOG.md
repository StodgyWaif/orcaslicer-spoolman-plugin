# Changelog

## 1.0.85
- Fixed OrcaCloud release publishing to avoid overwriting the checked-out plugin
  file and use the plugin-specific publishing endpoint.
- No user-facing plugin behavior changes.

## 1.0.84
- Added platform-aware OrcaSlicer configuration directory discovery for
  Windows, Linux, Linux Flatpak, and macOS.
- Changed distribution filename to spoolman_plugin_any.py for universal
  OrcaCloud platform targeting.
- Updated GitHub release-asset selection to prefer the universal plugin while
  retaining recognition of older Windows release assets.
- Added a SpoolMan connection hint explaining default port 7912 and reverse
  proxy configurations.
- Added automated platform-path and release-asset checks.
- Added manually triggered draft GitHub Release preparation; public publication
  remains a separate approval step that triggers OrcaCloud publishing.
- Verified local installation on Windows 11 and Ubuntu Desktop 26.04 with
  OrcaSlicer 2.5.4 Flatpak. macOS and Plugin Hub Linux installation are pending.

## 1.0.75

Development prerelease for external testing.

- Fixed persistent data issue conflicting with cloud update.

## 1.0.74

Development prerelease for external testing.

- Fixed minor theme issues.

## 1.0.73

Development prerelease for external testing.

- Fixed issue where if both tabs were hidden plugin would not load.

## 1.0.72

Development prerelease for external testing.

- Completed the development hardening pass.
- Added distinct documentation, bug-report, and feature-request routes.
- Removed obsolete hard-coded Importer theme colors.
- Preserved the full-height themed page background.

## 1.0.71.2.1

- Corrected the main Importer viewport background in the Light theme.

## 1.0.71.2

- Clarified temporary bulk-update field selections.
- Clarified spool groups versus linked preset files.

## 1.0.71.1

- Reworked Indexed Profile Management into the Managed Orca Profiles workflow.

## 1.0.71

- Added bulk managed-field maintenance controls.

## 1.0.70.2

- Separated Plugin Updates and Help and Feedback into independent settings cards.

## 1.0.70.1

- Corrected the update-check startup-order failure.

## 1.0.70

- Added Stable and Development update-notification channels.

## 1.0.69.1

- Moved field discovery into Field Mappings.
- Added the complete built-in and custom SpoolMan field reference table.

## 1.0.69

- Added configurable field mappings and granular plate-temperature mappings.

## 1.0.68

- Added SpoolMan built-in and custom-field discovery.

## 1.0.67

- Completed release hardening and removed obsolete cross-tab navigation code.

## 1.0.66

- Added expanded Orca field support and additional plate temperatures.

## 1.0.65

- Added configurable columns, low-filament status and filters, and spool-record links.
