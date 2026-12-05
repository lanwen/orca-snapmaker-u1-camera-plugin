# Connection and updates

[Back to the README](../README.md)

## Printer connection

Without an explicit host, the plugin asks to read the selected Snapmaker U1 preset's address and API key.
The confirmation also covers reading that selected preset's JSON file if Orca's API has no address.
Choose Yes to use the preset connection, or No to configure a host manually.
The plugin saves your choice as `allow_preset_connection` in Config.
This single approval covers all selected U1 presets, so switching presets does not show another prompt.
Existing global approvals remain valid.
The current saved decision is checked before each connection-setting read.

Set `allow_preset_connection` to `false` to revoke access, or to `null` to ask again.
Clearing the setting also requires fresh consent.
If the plugin cannot save the decision, it blocks access and asks you to configure a host manually or reload the plugin.

If the page asks for an address, open the plugin's Config tab and save:

```json
{"host": "http://YOUR_PRINTER_IP"}
```

Use the port that serves Moonraker on your printer.
The stock U1 works on port 80.
An explicit port such as `:7125` is also accepted.
A configured host overrides the selected preset until you clear it.
With an explicit host, the plugin does not read the selected preset or ask for preset connection access.
It keeps the camera and light controls available regardless of the selected preset.
If the plugin cannot determine a valid address, the page shows a warning with configuration instructions.
Orca saves this host in its local plugin settings.

Use the manual host on a trusted LAN.
The stock HTTP connection is unencrypted.
The manual host does not reuse the selected preset's API key.
For an authenticated printer, use a selected preset that exposes both the host and API key through Orca's API.
See [connection discovery](reference.md#connection-discovery) for the API limitations.

## Printer screen

The printer screen requires Snapmaker U1 Extended Firmware.
In the firmware settings, turn on **Web → Remote Screen Access**.
Set `"device_screen": true` in the plugin's Config to show the display.
The display is hidden by default. Set `"device_screen": false` to hide it again.

The screen starts collapsed beside Light when there is room. Click the **Printer screen** pill to open it in place.
The plugin fetches screen frames only while it is open.
Drag the top-left grip to move the screen.
Use the focus button to enlarge it, or minimize it to a single line and click that line to restore it.
Hold the lock button for 600 ms to enable taps and swipes. Click the lock again to disable touch.

## Camera diagnostics

Restart OrcaSlicer and reproduce the problem. Open **Help > Show Configuration Folder**,
open `log`, and find the newest `python_*.log`. Include the lines beginning with
`[Snapmaker U1 Tab]` and your OrcaSlicer and plugin versions when reporting the issue.

- **Page capability created** means Orca loaded the camera tab capability.
- **Orca requested camera HTML** means Orca asked the plugin for the tab content.
- **Camera page sent activity** means the webview sent its first activity message back to the plugin.
- **Printer connection blocked** gives the reason the plugin could not resolve the printer address.
- **Camera failure** records the same code and request result shown in the camera error indicator.

The plugin's diagnostic lines stay in the local log and omit printer addresses and API keys.
Repeated failures are deduplicated. Connection and camera diagnostics can each log at most one
failure per minute, even when the error changes during a retry.
See the [OrcaSlicer plugin logging reference](https://github.com/OrcaSlicer/OrcaSlicer/wiki/plugin_development#how-errors-are-surfaced).

## Updates

Deactivate the plugin, install the updated file, and reactivate it.
If Orca does not notice the update, use Refresh in the Plugins window.
Installed local files live under `~/Library/Application Support/OrcaSlicer/orca_plugins/` on macOS.
