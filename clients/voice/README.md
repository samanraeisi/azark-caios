# AZARK Voice Daemon (offline, hands-free)

A lightweight cross-platform voice client for AZARK OS. It listens on CPU
with an offline wake word + VAD (0% GPU at idle), transcribes English
commands through the local `azark_speaches` container
(faster-whisper STT + Kokoro TTS), dispatches them to the AZARK Operator on
`:8000`, and speaks concise replies sentence-by-sentence with barge-in
interruption support.

```
mic ──► wake word (hey_jarvis, openWakeWord/CPU) / silence VAD
      ──► WAV ──► Speaches STT  POST /v1/audio/transcriptions  (language="en")
      ──► AZARK Operator       POST /api/v1/operator/tasks     (X-AZARK-API-KEY)
      ──► reply ──► Speaches TTS POST /v1/audio/speech (Kokoro, af_heart)
      ──► speaker (barge-in: stop event checked before every sentence)
```

## 🔒 Security invariant: voice never approves

Voice commands **must never approve or auto-grant PolicyGate write
operations**. If the Operator pauses a task for approval
(`state="PAUSED_FOR_APPROVAL"`, `pending_approval_id`, `requires_approval`,
or any pending approval card), the daemon speaks **only**:

> "This needs approval. Please approve it in the AZARK user interface or
> with your hardware key. I will not approve it by voice."

and **never** calls any approval/decision/resume endpoint. Approvals stay
in the AZARK UI (PolicyGate dashboard) or on a hardware key.

## Configuration (environment only, loopback defaults)

| Variable | Default | Meaning |
|---|---|---|
| `AZARK_API_URL` | `http://127.0.0.1:8000` | AZARK backend base URL |
| `AZARK_SPEACHES_URL` | `http://127.0.0.1:18000` | Speaches base URL (see port note below) |
| `AZARK_API_KEY` | *(unset)* | Operator credential, sent as `X-AZARK-API-KEY`. **Never hardcode it.** Use an OPERATOR-role key. |
| `AZARK_WAKE_MODEL` | `hey_jarvis` | openWakeWord model name |
| `AZARK_STT_MODEL` | `Systran/faster-whisper-small` | faster-whisper model on Speaches |
| `AZARK_TTS_MODEL` | `speaches-ai/Kokoro-82M-v1.0-ONNX-fp16` | Kokoro TTS model on Speaches |
| `AZARK_TTS_VOICE` | `af_heart` | Kokoro voice |

Optional tuning: `AZARK_VOICE_SESSION_ID` (default `voice-daemon`),
`AZARK_VOICE_SAMPLE_RATE` (16000), `AZARK_VOICE_SILENCE_MS` (800),
`AZARK_VOICE_MAX_RECORD_S` (15), `AZARK_VOICE_HTTP_TIMEOUT_S` (180).

> **Speaches port note:** the bundled `azark_speaches` compose service
> publishes `127.0.0.1:18000:8000` (see `backend/azark_backend/docker-compose.yml`).
> If you use that stack, set `AZARK_SPEACHES_URL=http://127.0.0.1:18000`
> (or publish the container on 8001) — the daemon default is 8001 per spec.

Operator contract (verified against `api/v1/operator_router.py`):
`POST /api/v1/operator/tasks` with `{"instruction": ..., "session_id": ...}`
returns `{"status": "ok", "task": {..., "state", "final_response",
"pending_approval_id", "step_execution_output"}, "metadata": {"fast_path": true}}`
for deterministic read-only Fast-Path replies.

## Fedora 45 (PipeWire / PortAudio)

```bash
sudo dnf install -y portaudio python3-devel pipewire pipewire-pulse
cd clients/voice
python3 -m venv .venv
. .venv/bin/activate
pip install -r requirements.txt

cat > ~/.config/azark-voice.env <<'EOF'
AZARK_API_URL=http://127.0.0.1:8000
AZARK_SPEACHES_URL=http://127.0.0.1:18000
AZARK_API_KEY=<operator-key-from-backend-.env>
EOF
```

systemd `--user` service (`~/.config/systemd/user/azark-voice.service`):

```ini
[Unit]
Description=AZARK offline voice daemon
After=pipewire.service network.target

[Service]
EnvironmentFile=%h/.config/azark-voice.env
WorkingDirectory=%h/AZARK-core/clients/voice
ExecStart=%h/AZARK-core/clients/voice/.venv/bin/python azark_voice_daemon.py --listen
Restart=on-failure
RestartSec=3

[Install]
WantedBy=default.target
```

```bash
systemctl --user daemon-reload
systemctl --user enable --now azark-voice.service
journalctl --user -u azark-voice.service -f
```

## Windows 11 (WASAPI)

In PowerShell (PortAudio uses the WASAPI host API for the default
microphone/speaker automatically):

```powershell
cd clients\voice
py -3.12 -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt

$env:AZARK_API_URL = "http://127.0.0.1:8000"
$env:AZARK_SPEACHES_URL = "http://127.0.0.1:18000"
$env:AZARK_API_KEY = "<operator-key-from-backend-.env>"
python azark_voice_daemon.py --listen
```

For autostart, create a Scheduled Task (trigger: at logon, action:
`python azark_voice_daemon.py --listen` with the env vars set in the task).

## Usage

```bash
# No microphone — full Operator dispatch, reply printed (add --speak for audio):
python azark_voice_daemon.py --dry-run-text "list mcp servers"

# Loopback reachability for AZARK (:8000) and Speaches:
python azark_voice_daemon.py --check

# Live hands-free loop (wake word + VAD):
python azark_voice_daemon.py --listen
```

Say the wake word ("Hey Jarvis"), then an English command such as
"list mcp servers" or "system status". Read-only Fast-Path answers are
spoken immediately; anything that needs a PolicyGate grant pauses in the
Operator and the daemon only speaks the UI-approval notice above.

## Offline tests (no mic, no GPU)

```bash
./backend/azark_backend/.venv/bin/pytest clients/voice/tests/test_voice_daemon.py -q
```

## Troubleshooting

- **401 from Operator** — `AZARK_API_KEY` missing/wrong role; use the
  OPERATOR key (`AZARK_API_KEY` in the backend `.env`), sent as
  `X-AZARK-API-KEY`.
- **Speaches unreachable** — check the container is up and
  `AZARK_SPEACHES_URL` matches its published port (compose default 18000).
- **No wake word** — `openWakeWord` not installed or model load failed;
  the daemon logs a warning and falls back to VAD-only listening. Verify
  with `python -c "import audio_pipeline; print(audio_pipeline.audio_backends_available())"`.
- **Wrong microphone (Windows)** — set the intended device as the Windows
  default recording device (WASAPI default), or pick it by index in
  sounddevice.
