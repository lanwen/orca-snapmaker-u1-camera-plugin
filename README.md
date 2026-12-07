<p align="center">
  <img src="docs/branding/u1-app-icon.png" alt="Snapmaker U1 camera plugin logo" width="160" height="160">
</p>

# orca-snapmaker-u1-camera-plugin

A dedicated Snapmaker U1 tab with a full-viewport camera, printer status, and a chamber light toggle.

![Snapmaker U1 camera tab in Printing, with Preparing, Paused, and Complete statistics](docs/images/snapmaker-u1-states.png)

*Simulated Orca views with fixed sample data.*

## Install

Requires an OrcaSlicer nightly with the Python Pages plugin API and a printer reachable on your local network.
The stock HTTP connection is unencrypted, so use a trusted network.

1. Download `orca-snapmaker-u1-camera-plugin_any.py` from [Releases](https://github.com/lanwen/orca-snapmaker-u1-camera-plugin/releases).
   Older releases omit `_any` from the filename.
2. Open File → Plugins, choose Install local plugin, and select the downloaded file.
3. Activate orca-snapmaker-u1-camera-plugin.
   Orca installs its Python dependencies.
4. Allow the background thread and access to your printer when Orca asks.
5. Select a Snapmaker U1 printer in Prepare, then open the Snapmaker U1 tab.

The plugin asks once before using selected U1 presets' addresses and API keys and remembers your choice.
You can decline and configure an address manually instead.
If the page asks for an address, open the plugin's Config tab and save:

```json
{"host": "http://YOUR_PRINTER_IP"}
```

This address works regardless of the selected printer preset and overrides its connection settings until you clear it.
For custom ports or printers that require an API key, see [connection configuration](docs/configuration.md#printer-connection).

## Use

Click the play overlay to start the camera.
Hover over the player to reveal Stop.
Keyboard focus and touch also reveal the control.
The indicator above Stop shows FPS while images arrive, an orange counter during interruptions, and a red outline with the error after five seconds.
The light toggle works with playback started or stopped.
The interactive printer screen appears when Extended Firmware has Remote Screen Access enabled. See [printer screen setup](docs/configuration.md#printer-screen).

During preparation, statistics show the slicer’s original print plan and an approximate “after” finish time, with a moving gradient to indicate activity.
Elapsed time uses a stopwatch format with seconds from the latest printer update.
Supported OrcaSlicer jobs show approximate time left and finish time once model printing is confirmed at normal speed.
When the inputs cannot support a finish estimate, the original plan remains visible without a finish forecast.

During a print, four index tabs show toolheads 1–4, with the connected head linked to its temperature.
The filament path uses the filament color and animates only during confirmed model printing; preparation and other non-printing phases use a neutral, static line.
Hover over or focus the statistics block to reveal the other heads' reported materials and colors.
Hover over, focus, or tap the active tab to see its slicing profile and layer height when file metadata provides them.
The tooltip stays above the statistics block and its text can be selected.
Tabs are hidden in Standby and Complete, and all hardware details are hidden while printer status is unavailable.
The bed temperature remains visible when the printer reports it.

Leaving the tab stops playback.
Returning shows the play overlay.
Switching to another app while the tab remains visible keeps playback running.

## Limitations

- The stock camera feed delivers roughly 4–5 FPS.
- Orca cannot hide the tab for other printers.
  Without an explicit plugin host, the plugin requires a U1 preset with an address.
- The light stays in its last state after leaving the page.

## Documentation

- [Connection configuration and updates](docs/configuration.md)
- [Development and local builds](docs/development.md)
- [Release automation](docs/releases.md)
- [Technical behavior and API references](docs/reference.md)

The repository's [PR skill](.agents/skills/pr/SKILL.md) is adapted from [humanlayer/skills](https://github.com/humanlayer/skills).

This project uses the [MIT license](LICENSE).
