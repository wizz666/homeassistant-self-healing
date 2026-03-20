"""
Self-Healing Home Assistant v3 – Observe, Suggest & Approve
Analyserar HA-loggar med AI. Fixbara problem hamnar i en godkännandekö.
Ingenting sker automatiskt – användaren godkänner varje åtgärd.
Auto-fix-läge kräver PIN-verifiering och är tidsbegränsat.

v2: restart_addon fix_type, mobilnotifikationer med direktknappar.
v3: addon-loggar, diff-analys (NY vs ÅTER), undviker kö-spam.
"""
import pathlib
import json
import re
import os
import hashlib
from datetime import datetime, timedelta

QUEUE_FILE        = pathlib.Path('/config/.self_healing_queue.json')
LAST_FINDINGS_FILE = pathlib.Path('/config/.self_healing_last_findings.json')


# ─── PIN & Auto-fix-hjälpare ────────────────────────────────────────────────

def _hash_pin(pin):
    return hashlib.sha256(str(pin).strip().encode()).hexdigest()


def _is_autofix_active():
    if state.get('input_boolean.self_healing_auto_fix') != 'on':
        return False
    expires_str = state.get('input_text.self_healing_autofix_expires') or ''
    if expires_str in ('', 'unknown', 'none'):
        return False
    try:
        expires = datetime.fromisoformat(expires_str)
        if datetime.now() > expires:
            input_boolean.turn_off(entity_id='input_boolean.self_healing_auto_fix')
            state.set('input_text.self_healing_autofix_expires', '')
            return False
        return True
    except Exception:
        return False


def _get_notify_target():
    """Returnerar notify-tjänstens suffix, t.ex. 'mobile_app_iphone' eller ''."""
    val = state.get('input_text.self_healing_notify_target') or ''
    if val in ('', 'unknown', 'none'):
        return ''
    return val.strip()


# ─── Kö-hantering (fil-I/O via task.executor med pathlib) ───────────────────

def _queue_sensor(queue):
    first = queue[0] if queue else {}
    state.set('sensor.self_healing_pending_count', len(queue), {
        'pending': queue,
        'first_id': first.get('id', ''),
        'first_title': first.get('title', ''),
        'first_suggestion': first.get('suggestion', ''),
        'first_fix_type': first.get('fix_type', 'manual'),
        'friendly_name': 'Self-Healing Väntande'
    })


async def _load_queue():
    try:
        text = await task.executor(QUEUE_FILE.read_text, encoding='utf-8')
        return json.loads(text)
    except Exception:
        return []


async def _save_queue(queue):
    data = json.dumps(queue, ensure_ascii=False, indent=2)
    await task.executor(QUEUE_FILE.write_text, data, encoding='utf-8')


# ─── Log-hantering ───────────────────────────────────────────────────────────

def _strip_ansi(text):
    ansi = re.compile(r'\x1B(?:[@-Z\\-_]|\[[0-?]*[ -/]*[@-~])')
    return ansi.sub('', text)


def _process_logs(raw, max_lines=300):
    clean = _strip_ansi(raw)
    all_lines = clean.splitlines()
    error_lines = [l for l in all_lines if 'ERROR' in l or 'WARNING' in l or 'CRITICAL' in l]
    seen = []
    unique = []
    for line in error_lines:
        key = re.sub(r'\d{2}:\d{2}:\d{2}\.\d+', '', line)[:120]
        if key not in seen:
            seen.append(key)
            unique.append(line)
    return '\n'.join(unique[-max_lines:])


# ─── Diff-hantering ──────────────────────────────────────────────────────────

def _finding_key(finding):
    """Unik nyckel per fynd baserat på titel + kategori."""
    return f"{finding.get('category','')}/{finding.get('title','')[:60]}"


async def _load_last_findings():
    try:
        text = await task.executor(LAST_FINDINGS_FILE.read_text, encoding='utf-8')
        return json.loads(text)
    except Exception:
        return []


async def _save_last_findings(findings):
    data = json.dumps([_finding_key(f) for f in findings], ensure_ascii=False)
    await task.executor(LAST_FINDINGS_FILE.write_text, data, encoding='utf-8')


# ─── HTTP via aiohttp ────────────────────────────────────────────────────────

async def _fetch_logs():
    import aiohttp
    token = os.environ.get('SUPERVISOR_TOKEN', '')
    headers = {'Authorization': f'Bearer {token}'}
    async with aiohttp.ClientSession() as session:
        async with session.get(
            'http://supervisor/core/logs',
            headers=headers,
            timeout=aiohttp.ClientTimeout(total=20)
        ) as resp:
            return await resp.text(encoding='utf-8', errors='replace')


async def _fetch_addon_list():
    """Returnerar lista med {slug, name, state} för alla installerade addons."""
    import aiohttp
    token = os.environ.get('SUPERVISOR_TOKEN', '')
    headers = {'Authorization': f'Bearer {token}'}
    async with aiohttp.ClientSession() as session:
        async with session.get(
            'http://supervisor/addons',
            headers=headers,
            timeout=aiohttp.ClientTimeout(total=10)
        ) as resp:
            data = await resp.json()
    return data.get('data', {}).get('addons', [])


async def _fetch_addon_logs(slug):
    """Hämtar loggar för ett specifikt addon. Returnerar tom sträng vid fel."""
    import aiohttp
    token = os.environ.get('SUPERVISOR_TOKEN', '')
    headers = {'Authorization': f'Bearer {token}'}
    try:
        async with aiohttp.ClientSession() as session:
            async with session.get(
                f'http://supervisor/addons/{slug}/logs',
                headers=headers,
                timeout=aiohttp.ClientTimeout(total=10)
            ) as resp:
                if resp.status == 200:
                    return await resp.text(encoding='utf-8', errors='replace')
    except Exception:
        pass
    return ''


async def _build_log_context():
    """Bygger kombinerad loggtext: core + konfigurerade addons."""
    sections = []

    # Core-loggar
    try:
        raw = await _fetch_logs()
        core_errors = _process_logs(raw, max_lines=200)
        if core_errors.strip():
            sections.append(f"=== CORE ===\n{core_errors}")
    except Exception as e:
        log.error(f"Self-Healing: core-loggläsning misslyckades: {e}")

    # Addon-loggar
    slugs_config = state.get('input_text.self_healing_addon_slugs') or 'auto'
    if slugs_config in ('unknown', 'none', ''):
        slugs_config = 'auto'

    if slugs_config.strip() == 'auto':
        try:
            addons = await _fetch_addon_list()
            slugs = [a['slug'] for a in addons if a.get('state') == 'started']
        except Exception:
            slugs = []
    else:
        slugs = [s.strip() for s in slugs_config.split(',') if s.strip()]

    for slug in slugs:
        try:
            raw = await _fetch_addon_logs(slug)
            if not raw.strip():
                continue
            errors = _process_logs(raw, max_lines=80)
            if errors.strip():
                # Hitta addon-namn om möjligt
                name = slug
                sections.append(f"=== ADDON: {name} ({slug}) ===\n{errors}")
        except Exception:
            pass

    return '\n\n'.join(sections)


async def _restart_addon_api(slug):
    """Starta om ett addon via supervisor API. Returnerar (success, msg)."""
    import aiohttp
    token = os.environ.get('SUPERVISOR_TOKEN', '')
    headers = {'Authorization': f'Bearer {token}', 'Content-Type': 'application/json'}
    async with aiohttp.ClientSession() as session:
        async with session.post(
            f'http://supervisor/addons/{slug}/restart',
            headers=headers,
            timeout=aiohttp.ClientTimeout(total=30)
        ) as resp:
            if resp.status in (200, 204):
                return True, f"Addon '{slug}' omstartad."
            body = await resp.text()
            return False, f"Addon-omstart misslyckades ({resp.status}): {body[:120]}"


async def _call_openai_compat(api_key, prompt, system, base_url, model):
    """Anropar valfri OpenAI-kompatibel endpoint (Groq, Ollama, OpenRouter, LM Studio…)."""
    import aiohttp
    headers = {
        'Content-Type': 'application/json',
        'Authorization': f'Bearer {api_key}'
    }
    body = {
        'model': model,
        'messages': [
            {'role': 'system', 'content': system},
            {'role': 'user', 'content': prompt}
        ],
        'temperature': 0.1,
        'max_tokens': 1800,
        'response_format': {'type': 'json_object'}
    }
    url = base_url.rstrip('/') + '/chat/completions'
    async with aiohttp.ClientSession() as session:
        async with session.post(
            url,
            headers=headers,
            json=body,
            timeout=aiohttp.ClientTimeout(total=60)
        ) as resp:
            data = await resp.json()
    return data['choices'][0]['message']['content']


async def _call_anthropic(api_key, prompt, system):
    import aiohttp
    headers = {
        'Content-Type': 'application/json',
        'x-api-key': api_key,
        'anthropic-version': '2023-06-01'
    }
    body = {
        'model': 'claude-haiku-4-5-20251001',
        'max_tokens': 1800,
        'system': system,
        'messages': [{'role': 'user', 'content': prompt}]
    }
    async with aiohttp.ClientSession() as session:
        async with session.post(
            'https://api.anthropic.com/v1/messages',
            headers=headers,
            json=body,
            timeout=aiohttp.ClientTimeout(total=30)
        ) as resp:
            data = await resp.json()
    return data['content'][0]['text']


def _extract_json(text):
    if isinstance(text, dict):
        return text
    try:
        return json.loads(text)
    except (json.JSONDecodeError, TypeError):
        pass
    match = re.search(r'\{.*\}', text, re.DOTALL)
    if match:
        return json.loads(match.group())
    raise ValueError(f"Ingen JSON i svar: {text[:200]}")


# ─── Provider-presets ────────────────────────────────────────────────────────

PROVIDER_PRESETS = {
    'groq':        {'base_url': 'https://api.groq.com/openai/v1',  'model': 'llama-3.3-70b-versatile'},
    'openrouter':  {'base_url': 'https://openrouter.ai/api/v1',    'model': 'meta-llama/llama-3.3-70b-instruct:free'},
    'ollama':      {'base_url': 'http://localhost:11434/v1',        'model': 'llama3.2:latest',   'api_key': 'ollama'},
    'lmstudio':    {'base_url': 'http://localhost:1234/v1',         'model': 'local-model',       'api_key': 'lm-studio'},
    'openai':      {'base_url': 'https://api.openai.com/v1',        'model': 'gpt-4o-mini'},
}

# ─── Systemprompt ────────────────────────────────────────────────────────────

SYSTEM_PROMPT = """Du är en Home Assistant-expert som analyserar felloggar.
Svara ALLTID med giltig JSON i exakt detta format:
{
  "findings": [
    {
      "severity": "error",
      "category": "zigbee",
      "title": "Kort titel (max 55 tecken)",
      "description": "Vad som händer (max 180 tecken)",
      "suggestion": "Konkret åtgärd (max 180 tecken)",
      "fix_type": "manual",
      "fix_params": {}
    }
  ],
  "summary": "2 fel, 3 varningar hittade"
}
fix_type:
  manual            – kräver manuell åtgärd
  reload_automations – kör automation.reload
  reload_scripts    – kör script.reload
  reload_all        – kör homeassistant.reload_all
  restart_addon     – starta om ett addon; sätt fix_params: {"addon_slug": "mqtt"}

Vanliga addon_slug: mqtt (Mosquitto), zigbee2mqtt, esphome, mariadb, studio_code_server.
Regler: max 8 findings, gruppera liknande fel, utelämna triviala MQTT duplicate IDs."""


# ─── Fix-exekutorer ──────────────────────────────────────────────────────────

async def _execute_fix(finding):
    fix_type = finding.get('fix_type', 'manual')
    fix_params = finding.get('fix_params') or {}

    if fix_type == 'reload_automations':
        automation.reload()
        return True, "Automationer omladdade."
    elif fix_type == 'reload_scripts':
        script.reload()
        return True, "Scripts omladdade."
    elif fix_type == 'reload_all':
        homeassistant.reload_all()
        return True, "All konfiguration omladdad."
    elif fix_type == 'restart_addon':
        slug = fix_params.get('addon_slug', '')
        if not slug:
            return False, "fix_params.addon_slug saknas – kan ej starta om."
        return await _restart_addon_api(slug)
    elif fix_type == 'manual':
        return False, "Manuell åtgärd krävs."
    else:
        return False, f"Okänd fix-typ: {fix_type}"


# ─── Notifikationer ──────────────────────────────────────────────────────────

def _notify_finding(fix_id, finding):
    sev = finding.get('severity', 'info')
    sev_label = 'FEL' if sev == 'error' else 'VARNING' if sev == 'warning' else 'INFO'
    fix_type = finding.get('fix_type', 'manual')

    if fix_type == 'manual':
        title = f"[{sev_label}] {finding['title']}"
        message = (
            f"{finding['description']}\n\n"
            f"**Åtgärd:** {finding['suggestion']}\n\n"
            f"*Kräver manuell åtgärd.*"
        )
    else:
        title = f"[{sev_label}] Godkänn: {finding['title']}"
        message = (
            f"{finding['description']}\n\n"
            f"**AI föreslår:** {finding['suggestion']}\n\n"
            f"*Öppna Self-Healing-dashboarden för att godkänna eller avvisa.*"
        )

    persistent_notification.create(
        title=title,
        message=message,
        notification_id=f"sh_{fix_id}"
    )

    # Mobilnotifikation med direktknappar (om target konfigurerat och fix ej manuell)
    notify_target = _get_notify_target()
    if notify_target and fix_type != 'manual':
        service.call('notify', notify_target,
            title=title,
            message=message,
            data={
                'tag': f"sh_{fix_id}",
                'actions': [
                    {'action': f"SH_APPROVE_{fix_id}", 'title': 'Godkänn'},
                    {'action': f"SH_DECLINE_{fix_id}", 'title': 'Avvisa'}
                ]
            }
        )


def _send_mobile(notify_target, title, message, tag=None):
    """Skicka enkel mobilnotis utan knappar."""
    extra = {}
    if tag:
        extra['tag'] = tag
    service.call('notify', notify_target,
        title=title,
        message=message,
        data=extra
    )


# ─── Mobilknappar – event-lyssnare ────────────────────────────────────────────

@event_trigger("mobile_app_notification_action")
async def _handle_mobile_action(action=None, **kwargs):
    """Lyssnar på Godkänn/Avvisa-knappar från mobilnotifikationer."""
    if not action:
        return
    if action.startswith("SH_APPROVE_"):
        fix_id = action[len("SH_APPROVE_"):]
        log.info(f"Self-Healing: mobilgodkännande för '{fix_id}'")
        await self_healing_approve(fix_id=fix_id)
    elif action.startswith("SH_DECLINE_"):
        fix_id = action[len("SH_DECLINE_"):]
        log.info(f"Self-Healing: mobilavvisning för '{fix_id}'")
        await self_healing_decline(fix_id=fix_id)


# ─── Huvudanalys ─────────────────────────────────────────────────────────────

@service
async def self_healing_analyze(trigger_type="manual"):
    """Analysera HA-loggar och skapa fynd med åtgärdsförslag."""

    provider = state.get('input_text.self_healing_ai_provider') or 'groq'
    if provider in ('unknown', 'none', ''):
        provider = 'groq'

    # Hämta API-nyckel
    api_key = state.get('input_text.self_healing_ai_key') or ''
    if api_key in ('unknown', 'none'):
        api_key = ''

    # Låna Groq-nyckel: AI Hub → Grocery Tracker → tom
    if not api_key and provider == 'groq':
        api_key = state.get('input_text.ai_hub_groq_key') or ''
        if api_key in ('unknown', 'none'):
            api_key = ''

    # Hämta base_url och model — börja med manuella värden, fyll på med preset
    base_url = state.get('input_text.self_healing_ai_base_url') or ''
    if base_url in ('unknown', 'none'):
        base_url = ''
    model = state.get('input_text.self_healing_ai_model') or ''
    if model in ('unknown', 'none'):
        model = ''

    # Fyll på med preset-värden för kända providers
    preset = PROVIDER_PRESETS.get(provider, {})
    if not base_url:
        base_url = preset.get('base_url', '')
    if not model:
        model = preset.get('model', 'llama-3.3-70b-versatile')
    # Ollama/LM Studio behöver ingen riktig nyckel
    if not api_key and 'api_key' in preset:
        api_key = preset['api_key']

    # Kontrollera att vi har det vi behöver
    if not api_key and provider not in ('ha_ai_task', 'anthropic'):
        persistent_notification.create(
            title="Self-Healing: Saknar API-nyckel",
            message=f"Provider '{provider}' kräver en API-nyckel. Ange den under Self-Healing-inställningar.",
            notification_id="self_healing_no_key"
        )
        return
    if not api_key and provider == 'anthropic':
        persistent_notification.create(
            title="Self-Healing: Saknar API-nyckel",
            message="Anthropic kräver en API-nyckel. Ange den under Self-Healing-inställningar.",
            notification_id="self_healing_no_key"
        )
        return

    state.set('sensor.self_healing_status', 'analyzing', {
        'friendly_name': 'Self-Healing Status'
    })

    error_text = await _build_log_context()

    if not error_text.strip():
        state.set('sensor.self_healing_findings', 0, {
            'findings': [],
            'summary': 'Inga fel eller varningar hittades.',
            'last_run': datetime.now().strftime('%Y-%m-%d %H:%M'),
            'friendly_name': 'Self-Healing Fynd'
        })
        state.set('sensor.self_healing_status', 'ok', {'friendly_name': 'Self-Healing Status'})
        _queue_sensor([])
        await _save_last_findings([])
        return

    user_prompt = f"Analysera dessa Home Assistant-felloggar (indelade per källa):\n\n{error_text}"

    try:
        if provider == 'anthropic':
            raw = await _call_anthropic(api_key, user_prompt, SYSTEM_PROMPT)
        elif provider == 'ha_ai_task':
            raw = await ai_task.generate_data(
                task=f"{SYSTEM_PROMPT}\n\n{user_prompt}",
                data_structure={"findings": [], "summary": ""}
            )
        else:
            # Alla OpenAI-kompatibla providers: groq, ollama, lmstudio, openrouter, openai, openai_compat, ...
            if not base_url:
                log.error(f"Self-Healing: provider '{provider}' saknar base_url")
                state.set('sensor.self_healing_status', 'error', {'friendly_name': 'Self-Healing Status'})
                return
            raw = await _call_openai_compat(api_key, user_prompt, SYSTEM_PROMPT, base_url, model)

        parsed = _extract_json(raw)

    except Exception as e:
        log.error(f"Self-Healing: LLM-anrop misslyckades: {e}")
        state.set('sensor.self_healing_status', 'error', {'friendly_name': 'Self-Healing Status'})
        return

    findings = parsed.get('findings', [])
    summary = parsed.get('summary', f'{len(findings)} fynd')

    state.set('sensor.self_healing_findings', len(findings), {
        'findings': findings,
        'summary': summary,
        'last_run': datetime.now().strftime('%Y-%m-%d %H:%M'),
        'friendly_name': 'Self-Healing Fynd'
    })
    state.set('sensor.self_healing_status', 'ok', {'friendly_name': 'Self-Healing Status'})

    # Diff mot senaste analys — markera NY vs ÅTER
    last_keys = set(await _load_last_findings())
    for finding in findings:
        finding['is_new'] = _finding_key(finding) not in last_keys
    await _save_last_findings(findings)

    auto_fix = _is_autofix_active()
    queue = await _load_queue()
    existing_ids = [q.get('id', '') for q in queue]
    existing_keys = set([q.get('title', '')[:60] for q in queue])
    new_items = 0
    auto_fixed = 0

    for i, finding in enumerate(findings):
        ts = datetime.now().strftime('%Y%m%d_%H%M%S')
        fix_id = f"{ts}_{i}"
        fix_type = finding.get('fix_type', 'manual')

        is_new = finding.get('is_new', True)
        title_key = finding.get('title', '')[:60]
        already_queued = title_key in existing_keys

        if auto_fix and fix_type != 'manual':
            success, result_msg = await _execute_fix(finding)
            auto_fixed += 1
            sev_label = 'FEL' if finding.get('severity') == 'error' else 'VARNING'
            if success:
                notification_msg = (
                    f"[{sev_label}] {finding['title']}\n\n"
                    f"{result_msg}\n\n*Utfört automatiskt.*"
                )
                persistent_notification.create(
                    title="Self-Healing Auto-fix: Klar",
                    message=notification_msg,
                    notification_id=f"sh_{fix_id}_auto"
                )
                notify_target = _get_notify_target()
                if notify_target:
                    _send_mobile(notify_target,
                        title="Self-Healing: Auto-fix klar",
                        message=f"[{sev_label}] {finding['title']}\n{result_msg}",
                        tag=f"sh_{fix_id}_auto"
                    )
            else:
                # Kö bara om ny och inte redan i kön
                if is_new and not already_queued:
                    _notify_finding(fix_id, finding)
                    queue.append({
                        'id': fix_id,
                        'timestamp': datetime.now().strftime('%Y-%m-%d %H:%M'),
                        'title': finding.get('title', ''),
                        'description': finding.get('description', ''),
                        'suggestion': finding.get('suggestion', ''),
                        'fix_type': fix_type,
                        'fix_params': finding.get('fix_params') or {},
                        'severity': finding.get('severity', 'info'),
                        'category': finding.get('category', 'other')
                    })
                    new_items += 1
        else:
            # Notifiera alltid om ny, tyst om återkommande
            if is_new:
                _notify_finding(fix_id, finding)
            if fix_type != 'manual' and is_new and not already_queued:
                queue.append({
                    'id': fix_id,
                    'timestamp': datetime.now().strftime('%Y-%m-%d %H:%M'),
                    'title': finding.get('title', ''),
                    'description': finding.get('description', ''),
                    'suggestion': finding.get('suggestion', ''),
                    'fix_type': fix_type,
                    'fix_params': finding.get('fix_params') or {},
                    'severity': finding.get('severity', 'info'),
                    'category': finding.get('category', 'other')
                })
                new_items += 1

    await _save_queue(queue)
    _queue_sensor(queue)

    log.info(f"Self-Healing: klar – {summary}, {new_items} i kö, {auto_fixed} auto-fixade")


# ─── Godkännandeflöde ────────────────────────────────────────────────────────

@service
async def self_healing_approve(fix_id=None):
    """Godkänn och kör åtgärd. Utan fix_id = första i kön."""
    queue = await _load_queue()
    if not queue:
        persistent_notification.create(
            title="Self-Healing: Tom kö",
            message="Inga väntande åtgärder.",
            notification_id="sh_empty_queue"
        )
        return

    if not fix_id or fix_id in ('unknown', 'none', ''):
        fix_id = queue[0]['id']

    item = None
    for q in queue:
        if q.get('id') == fix_id:
            item = q
            break

    if not item:
        return

    success, result_msg = await _execute_fix(item)
    new_queue = [q for q in queue if q.get('id') != fix_id]
    await _save_queue(new_queue)
    _queue_sensor(new_queue)
    persistent_notification.dismiss(notification_id=f"sh_{fix_id}")

    if success:
        msg = f"**{item['title']}**\n\n{result_msg}\n\n*Ingen ytterligare åtgärd krävs.*"
        persistent_notification.create(
            title="Self-Healing: Klar",
            message=msg,
            notification_id=f"sh_{fix_id}_done"
        )
        notify_target = _get_notify_target()
        if notify_target:
            _send_mobile(notify_target,
                title="Self-Healing: Åtgärd klar",
                message=f"{item['title']}\n{result_msg}",
                tag=f"sh_{fix_id}_done"
            )
    else:
        persistent_notification.create(
            title="Self-Healing: Manuell åtgärd krävs",
            message=f"**{item['title']}**\n\nAI kunde inte utföra automatiskt.\n\n**Gör manuellt:** {item['suggestion']}",
            notification_id=f"sh_{fix_id}_done"
        )
    log.info(f"Self-Healing: godkänd åtgärd '{fix_id}' – {result_msg}")


@service
async def self_healing_decline(fix_id=None):
    """Avvisa åtgärd – notis tas bort, inget utförs."""
    queue = await _load_queue()
    if not fix_id or fix_id in ('unknown', 'none', ''):
        if queue:
            fix_id = queue[0]['id']
        else:
            return
    new_queue = [q for q in queue if q.get('id') != fix_id]
    await _save_queue(new_queue)
    _queue_sensor(new_queue)
    persistent_notification.dismiss(notification_id=f"sh_{fix_id}")
    log.info(f"Self-Healing: avvisad '{fix_id}'")


@service
async def self_healing_dismiss_all():
    """Rensa alla väntande notiser och kön."""
    queue = await _load_queue()
    for item in queue:
        persistent_notification.dismiss(notification_id=f"sh_{item['id']}")
    await _save_queue([])
    _queue_sensor([])
    log.info("Self-Healing: alla väntande rensade")


# ─── PIN & Auto-fix-tjänster ─────────────────────────────────────────────────

@service
async def self_healing_setup_pin(pin=None):
    """Sätt PIN första gången."""
    if not pin or str(pin).strip() == '':
        return
    stored = state.get('input_text.self_healing_pin_hash') or ''
    if stored not in ('', 'unknown', 'none'):
        persistent_notification.create(
            title="Self-Healing: PIN redan satt",
            message="Använd 'Byt PIN' för att ändra befintlig PIN.",
            notification_id="sh_pin_error"
        )
        return
    input_text.set_value(entity_id='input_text.self_healing_pin_hash', value=_hash_pin(pin))
    input_text.set_value(entity_id='input_text.self_healing_unlock_input', value='')
    persistent_notification.create(
        title="Self-Healing: PIN satt",
        message="Admin-PIN konfigurerad. Du kan nu aktivera auto-fix-läge.",
        notification_id="sh_pin_ok"
    )
    log.info("Self-Healing: admin-PIN konfigurerad")


@service
async def self_healing_change_pin(old_pin=None, new_pin=None):
    """Byt PIN – kräver nuvarande PIN."""
    if not old_pin or not new_pin:
        return
    stored = state.get('input_text.self_healing_pin_hash') or ''
    if stored in ('', 'unknown', 'none'):
        return
    input_text.set_value(entity_id='input_text.self_healing_unlock_input', value='')
    if _hash_pin(old_pin) != stored:
        persistent_notification.create(
            title="Self-Healing: Fel PIN",
            message="Nuvarande PIN stämmer inte.",
            notification_id="sh_pin_error"
        )
        return
    input_text.set_value(entity_id='input_text.self_healing_pin_hash', value=_hash_pin(new_pin))
    persistent_notification.create(
        title="Self-Healing: PIN uppdaterad",
        message="Admin-PIN har ändrats.",
        notification_id="sh_pin_ok"
    )
    log.info("Self-Healing: admin-PIN ändrad")


@service
async def self_healing_unlock_autofix(pin=None):
    """Aktivera auto-fix-läge med PIN."""
    if not pin or str(pin).strip() == '':
        pin = state.get('input_text.self_healing_unlock_input') or ''

    input_text.set_value(entity_id='input_text.self_healing_unlock_input', value='')

    stored = state.get('input_text.self_healing_pin_hash') or ''
    if stored in ('', 'unknown', 'none'):
        persistent_notification.create(
            title="Self-Healing: Ingen PIN konfigurerad",
            message="Sätt en admin-PIN först.",
            notification_id="sh_autofix_error"
        )
        return

    if _hash_pin(pin) != stored:
        persistent_notification.create(
            title="Self-Healing: Fel PIN",
            message="Auto-fix-läge kunde inte aktiveras.",
            notification_id="sh_autofix_error"
        )
        log.warning("Self-Healing: fel PIN vid auto-fix-aktivering")
        return

    hours_val = state.get('input_number.self_healing_autofix_hours') or '24'
    try:
        hours = float(hours_val)
    except Exception:
        hours = 24.0

    expires = datetime.now() + timedelta(hours=hours)
    input_text.set_value(
        entity_id='input_text.self_healing_autofix_expires',
        value=expires.isoformat()
    )
    input_boolean.turn_on(entity_id='input_boolean.self_healing_auto_fix')
    persistent_notification.create(
        title="Self-Healing: Auto-fix aktiverat",
        message=(
            f"Auto-fix aktivt i {int(hours)}h (till {expires.strftime('%Y-%m-%d %H:%M')}).\n\n"
            f"*Stäng av när som helst via dashboarden.*"
        ),
        notification_id="sh_autofix_on"
    )
    log.info(f"Self-Healing: auto-fix aktiverat i {hours}h")


@service
async def self_healing_lock_autofix():
    """Stäng av auto-fix (kräver ingen PIN)."""
    input_boolean.turn_off(entity_id='input_boolean.self_healing_auto_fix')
    input_text.set_value(entity_id='input_text.self_healing_autofix_expires', value='')
    persistent_notification.dismiss(notification_id='sh_autofix_on')
    persistent_notification.create(
        title="Self-Healing: Auto-fix avstängt",
        message="Alla åtgärder kräver nu manuellt godkännande.",
        notification_id="sh_autofix_off"
    )
    log.info("Self-Healing: auto-fix inaktiverat")


# ─── Schema ──────────────────────────────────────────────────────────────────

@time_trigger("cron(0 */6 * * *)")
async def self_healing_scheduled():
    """Schemalagd analys var 6:e timme (om aktiverat)."""
    if state.get('input_boolean.self_healing_auto_schedule') == 'on':
        await self_healing_analyze(trigger_type="scheduled")
