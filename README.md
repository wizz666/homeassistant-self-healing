# Self-Healing Home Assistant

[![Ko-fi](https://img.shields.io/badge/Ko--fi-Support_this_project-F16061?logo=ko-fi&logoColor=white)](https://ko-fi.com/wizz666)

AI-driven log analysis with an approval workflow and PIN-protected auto-fix mode for Home Assistant.

> **No similar integration exists in HACS.** This fills a real gap — instead of manually copy-pasting logs into an AI chat, Self-Healing does it automatically on a schedule or on demand, then waits for your approval before taking any action.

---

## Features

- **Automated log analysis** — fetches HA core logs + addon logs and sends them to an AI for diagnosis
- **Structured findings** — AI returns categorized findings with severity, description, and a concrete suggestion
- **Approval workflow** — fixable findings are queued; you approve or decline each one from the dashboard or your phone
- **Mobile action buttons** — push notifications with direct Approve/Decline buttons via HA Companion app
- **Diff analysis** — findings are marked `[NEW]` or `[RECURRING]` so you only get notified about new problems
- **PIN-protected auto-fix** — optionally enable fully automatic fixes for a configurable time window (1–168h)
- **Addon log analysis** — analyses logs from running addons (Mosquitto, Zigbee2MQTT, ESPHome, etc.), not just HA core
- **Flexible AI provider** — works with Groq (free), Anthropic, OpenAI, Ollama, LM Studio, OpenRouter, or any OpenAI-compatible endpoint

---

## How It Works

```
Observe → Suggest → Approve / Auto-fix
```

1. **Observe** — fetches HA core logs and addon logs via the Supervisor API, strips ANSI codes, deduplicates
2. **Suggest** — sends logs to the configured AI with a structured prompt; AI returns JSON with findings
3. **Approve** — fixable findings appear in the dashboard and as notifications; you approve or decline

---

## Fix Types

The AI can only perform whitelisted, safe actions:

| fix_type | Action |
|---|---|
| `manual` | Notification only — requires manual action |
| `reload_automations` | Calls `automation.reload` |
| `reload_scripts` | Calls `script.reload` |
| `reload_all` | Calls `homeassistant.reload_all` |
| `restart_addon` | Restarts a specific addon via Supervisor API (requires `fix_params.addon_slug`) |

---

## Installation

### 1. Prerequisites

- Home Assistant with **pyscript** custom component ([install via HACS](https://github.com/custom-components/pyscript))
- `card_mod` frontend card ([install via HACS](https://github.com/thomasloven/lovelace-card-mod))
- `custom:button-card` frontend card ([install via HACS](https://github.com/custom-cards/button-card))

### 2. Copy files

```
pyscript/self_healing.py          → <config>/pyscript/self_healing.py
self_healing_package.yaml         → <config>/packages/self_healing.yaml
self_healing_dashboard.yaml       → <config>/dashboards/self_healing.yaml
```

### 3. Enable packages in configuration.yaml

If you haven't already:

```yaml
homeassistant:
  packages: !include_dir_named packages
```

### 4. Register the dashboard

In `configuration.yaml`:

```yaml
lovelace:
  mode: storage
  dashboards:
    self-healing-dashboard:
      mode: yaml
      title: Self-Healing
      icon: mdi:stethoscope
      show_in_sidebar: true
      filename: dashboards/self_healing_dashboard.yaml
```

### 5. Restart Home Assistant

---

## Configuration

All settings are available in the Self-Healing dashboard under **Analysis Settings**.

### AI Provider

| Provider | Value | Notes |
|---|---|---|
| Groq | `groq` | Free tier, fast. Get key at [console.groq.com](https://console.groq.com) |
| Anthropic | `anthropic` | Claude models |
| OpenAI | `openai` | GPT models |
| OpenRouter | `openrouter` | Access to many models |
| Ollama (local) | `ollama` | No API key needed, runs locally |
| LM Studio | `lmstudio` | No API key needed, runs locally |
| Any OpenAI-compat | any name | Set Base URL + Model manually |
| HA built-in | `ha_ai_task` | Uses whichever AI is configured in HA |

Known providers (`groq`, `ollama`, `lmstudio`, `openrouter`, `openai`) automatically fill in Base URL and default model — just set the provider name and API key.

If you have **[AI Hub](https://github.com/wizz666/homeassistant-ai-hub)** installed, Self-Healing will automatically use its Groq key as fallback when no key is entered here.

### Addon Log Analysis

Set `Addon logs` to:
- `auto` — analyses all currently running addons (default)
- `mqtt,zigbee2mqtt,esphome` — only the specified addons (comma-separated slugs)

### Mobile Notifications

Enter your device name in `Mobile notification`, e.g. `mobile_app_johns_iphone`.

Find your device name under: **Settings → Apps → Companion App → Device name**.

Fixable findings will include **Approve** and **Decline** action buttons directly in the notification.

### Auto-Fix Mode

Auto-fix allows Self-Healing to perform approved fix types automatically without your interaction.

1. Set a PIN using the PIN field and the **Set PIN** button
2. Enter the PIN and press **Activate** to enable auto-fix for the configured number of hours
3. Press **Deactivate** at any time (no PIN required — low barrier to disable)

> Auto-fix only performs actions in the whitelist above. It will never modify config files, delete entities, or restart HA core.

---

## Sensors

Self-Healing creates three runtime sensors:

| Entity | Description |
|---|---|
| `sensor.self_healing_findings` | Number of findings; attributes: `findings[]`, `summary`, `last_run` |
| `sensor.self_healing_status` | `analyzing` / `ok` / `error` |
| `sensor.self_healing_pending_count` | Number of items in approval queue; attributes: `pending[]`, `first_*` |

---

## Services

| Service | Description |
|---|---|
| `pyscript.self_healing_analyze` | Run analysis (also triggered by schedule) |
| `pyscript.self_healing_approve` | Approve action (optional: `fix_id`; without = first in queue) |
| `pyscript.self_healing_decline` | Decline action (optional: `fix_id`) |
| `pyscript.self_healing_dismiss_all` | Clear all pending items |
| `pyscript.self_healing_setup_pin` | Set PIN for the first time (`pin`) |
| `pyscript.self_healing_change_pin` | Change PIN (`old_pin`, `new_pin`) |
| `pyscript.self_healing_unlock_autofix` | Enable auto-fix mode (`pin`) |
| `pyscript.self_healing_lock_autofix` | Disable auto-fix (no PIN required) |

---

## Scheduled Analysis

Enable **Scheduled (every 6h)** in the dashboard to run analysis automatically every 6 hours.

Recurring findings (seen in the previous run) are shown as `[RECURRING]` and do not generate new notifications or queue entries — only `[NEW]` findings notify you.

---

## Runtime Files

| File | Description |
|---|---|
| `/config/.self_healing_queue.json` | Pending approval queue |
| `/config/.self_healing_last_findings.json` | Keys from last analysis run (used for diff) |

---

## Changelog

### v3.0
- Addon log analysis via Supervisor API
- Diff analysis: findings marked `[NEW]` / `[RECURRING]`
- Recurring findings no longer spam notifications or queue

### v2.0
- `restart_addon` fix type with `fix_params.addon_slug`
- Mobile push notifications with Approve/Decline action buttons
- Configurable mobile notification target
- Flexible AI provider: any OpenAI-compatible endpoint
- Configurable Base URL and model
- AI Hub key fallback (optional)

### v1.0
- Initial release: log analysis, approval workflow, PIN-protected auto-fix

---

## Support

If you find this useful, a coffee is always appreciated ☕

[![ko-fi](https://ko-fi.com/img/githubbutton_sm.svg)](https://ko-fi.com/wizz666)

---

## License

MIT
