# Ideal Clima — Home Assistant Integration

Custom integration for **Ideal Clima** hydronic fan coil units connected over **Modbus TCP** or **Modbus RTU (RS-485)**, built on [`idealclima-modbus`](https://pypi.org/project/idealclima-modbus/) and Home Assistant's shared [`modbus-connection`](https://github.com/home-assistant-libs/modbus-connection) infrastructure (`homeassistant.components.modbus.async_get_unit`).

## Supported Models

- **Comfosplit IKARO HW**
- **Radiantore SKUDO DC Inverter** (with onboard controller `TQCT02`)

## Prerequisites

- **Home Assistant `2026.11.0` or newer**.
- **Modbus unit ID (`1–32`, excluding `15`)**: the unit's Modbus address **must be changed from the factory default `15`** before adding it to Home Assistant. Address `15` is reserved by Ideal Clima hardware for address programming only and does not support normal polling or control; the integration rejects `15` during setup and reconfiguration.
- **RS-485 serial parameters**: Ideal Clima factory default is `9600 bps`, `8N1`.
- **Modbus TCP**: reachable TCP gateway/bridge (default port `502`).

## Installation

### Option 1: Home Assistant Marketplace (`2026.11+`)

[![Open your Home Assistant instance and open a repository in the Marketplace.](https://my.home-assistant.io/badges/marketplace_repository.svg)](https://my.home-assistant.io/redirect/marketplace_repository/?owner=crug80&repository=idealclima-ha&category=integration)

1. Click the badge above to open this repository directly in Home Assistant's Marketplace, **or** open **Settings** → **Marketplace** manually (accept the community content notice if shown).
2. Search for **Ideal Clima** in the Marketplace catalog, or add it as a custom repository if it is not yet listed in the default catalog:
   - Choose **Add from Link** (custom repository) and paste `https://github.com/crug80/idealclima-ha`.
   - Connect your GitHub account if prompted (required to add custom repositories).
3. Select **Ideal Clima** and click **Install**.
4. Once installed, Home Assistant loads the integration so you can configure it right away; future releases are tracked under **Settings** → **Updates**.

### Option 2: Manual Installation

1. Download the latest release from [GitHub Releases](https://github.com/crug80/idealclima-ha/releases).
2. Copy the `custom_components/idealclima` directory into `<config>/custom_components/idealclima` inside your Home Assistant configuration folder.
3. Restart Home Assistant.

## Configuration

1. In Home Assistant, go to **Settings** → **Devices & services** → **Add integration** and select **Ideal Clima**.
2. Choose how the fan coil is connected:
   - **Modbus TCP**: select the **Model**, and enter **Host**, **Port** (default `502`), and **Modbus unit ID** (`1–32`, excluding `15`).
   - **Serial port (Modbus RTU)**: select the **Model**, **Serial port** (local port or network serial proxy), **Baud rate** (default `9600`), and **Modbus unit ID** (`1–32`, excluding `15`).
3. Home Assistant probes the unit before creating the config entry. On success, the device is created as `<Model Name> (<unit_id>)`.

### Reconfiguration

To change the **Model**, **Modbus unit ID**, **Host/Port**, **Serial port/Baud rate**, or even switch an existing unit between **Modbus TCP** and **Serial (Modbus RTU)** without losing entity IDs or history:

1. Go to **Settings** → **Devices & services** → **Ideal Clima**.
2. Open the menu (`⋮`) next to the device entry and select **Reconfigure**.
3. Pick the connection type and update the pre-filled settings.

> **Note (changing serial baud rate on a port in use):** Home Assistant's shared Modbus connection manager prevents opening the same serial port with two different baud rates simultaneously (`device_in_use`). To change the baud rate on a serial line that is already active, disable the config entries currently using that port first, reconfigure them with the new baud rate, and re-enable them.

## Data Updates & Bus Sharing

- **Polling interval**: both live readings (`0x04` input registers) and configuration settings (`0x03` holding registers) are polled every **15 seconds**, so changes made on the onboard panel or via IR remote are reflected in Home Assistant.
- **Responsive control updates**: after a `climate` command is acknowledged by the unit over Modbus, Home Assistant updates the climate state immediately (post-ACK optimistic update), resets the 15-second poll timer, and reconciles with hardware truth on the next poll (avoiding UI bounce on units whose holding registers update asynchronously). Configuration entities (`switch`, `number`, `select`) trigger an immediate refresh after each write.
- **Shared Modbus link & pacing**: connections are leased through Home Assistant's `modbus` integration (`async_get_unit`) with `200 ms` inter-frame spacing, `2 s` per-request timeout (via `idealclima-modbus`), and automatic retries on transient Modbus errors. Multiple Ideal Clima units (or other `modbus-connection` integrations) sharing the same RS-485 bus or TCP gateway automatically serialize requests without port conflicts.

## Supported Platforms & Entities

| Platform | Models | Entities & Notes |
| :--- | :--- | :--- |
| `climate` | IKARO HW, SKUDO DC Inverter | Main thermostat (`0.5 °C` step, `18.0–30.0 °C` default range or `28308`/`28309` limits on SKUDO; modes `OFF`, `COOL`, `DRY`, `FAN_ONLY`, `HEAT`, plus `AUTO` on SKUDO; fan modes `super_silence`, `low`, `medium`, `high`, `auto`) |
| `sensor` | IKARO HW, SKUDO DC Inverter | Ambient temperature (`46801`); on SKUDO also Coil temperature (`46802`), Fan speed RPM (`46804`), Active operating regime (`46807`: `cool` / `heat`) |
| `binary_sensor` | SKUDO DC Inverter | Valve command (`46805`); Diagnostic: Power state (`46806`), DC inverter motor alarm (`46808`), Ambient sensor alarm (`46809`), Coil sensor alarm (`46810`) |
| `switch` | SKUDO DC Inverter | Sleep mode (`28305`); Config: Key lock (`28304`), Anti-draft (`28315`), Super silence speed enabled (`28316`), Water valve actuator present (`28317`), Key lock function enabled (`28322`), IR remote active with key lock (`28323`), Onboard panel password protection (`28324`), Intermittent fan at target temperature (`28327`) |
| `number` | SKUDO DC Inverter | Auto-off timer (`28306`), Auto-on timer (`28307`); Config: Maximum target temperature (`28308`), Minimum target temperature (`28309`), Anti-draft threshold temperature (`28314`) |
| `select` | SKUDO DC Inverter | Config: Display temperature unit (`28319`: `Celsius` / `Fahrenheit`) |

## Known Limitations & Model Notes

- **Factory address `15`**: units still set to `unit_id = 15` cannot be polled or controlled and are blocked by the config flow.
- **Comfosplit IKARO HW**:
  - Turning the unit off sets fan speed register `28303` to `0` (`OFF`); the last active fan speed observed or set by the user is persisted across Home Assistant restarts and restored when turning back on. To turn the unit on with a different fan speed instead of restoring the previous one (and avoid an extra write to `28303`), select the desired fan mode (`climate.set_fan_mode`) before turning the unit on. If no active fan speed is known yet (for example on a fresh setup while the unit is already off), turning on raises a validation error prompting you to select a fan mode first.
  - Before powering on in `HEAT` or `COOL` mode, a valid target temperature (`18.0–30.0 °C`) must already be set on the unit; if the target register is uninitialized or out of range, turning the unit on without supplying a temperature raises a validation error prompting you to set a target temperature first (e.g. via `climate.set_temperature`). If a valid setpoint is already satisfied by the ambient temperature, the unit remains off per Ideal Clima's hardware logic.
  - `AUTO` mode and SKUDO configuration/diagnostic registers are not supported by IKARO HW hardware and are omitted.

## Diagnostics & Troubleshooting

If you encounter communication or register issues:

1. Go to **Settings** → **Devices & services** → **Ideal Clima** and open the affected device.
2. Click **Download diagnostics** (`⋮` → **Download diagnostics**).
3. The exported JSON contains coordinator status, device model, and all mapped `readings` and `settings` fields, with `host` automatically redacted.
4. Attach the diagnostics file when opening an issue on the [GitHub issue tracker](https://github.com/crug80/idealclima-ha/issues).

## Removal

1. Go to **Settings** → **Devices & services** → **Ideal Clima**.
2. Open the menu (`⋮`) next to each entry and select **Delete**.
3. If installed via the Marketplace, remove **Ideal Clima** from **Settings** → **Marketplace**; if installed manually, delete `<config>/custom_components/idealclima` and restart Home Assistant.

## Modbus Register Specifications

- [Comfosplit IKARO HW — Modbus RTU Specification](docs/modbus/ikaro-hw.md)
- [Radiantore SKUDO DC Inverter — Modbus RTU Specification](docs/modbus/skudo-dc-inverter.md)

## Development & Testing

```bash
uv sync --locked
uv run pytest
uv run ruff check .
uv run ruff format --check .
uv run mypy custom_components tests
```
