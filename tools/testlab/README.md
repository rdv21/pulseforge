# Isolated test-lab

Runs the REAL `WebServer` (real routes) + REAL `pulseforge/web/` UI with a stub
bridge, on a distinct port, so the mic routes/UI can be exercised without
starting the full app (no PipeWire-node collision with the live instance).

```bash
PULSEFORGE_CONFIG_DIR=/tmp/pf-sonar-cfg \
  .venv/bin/python tools/testlab/serve.py --port 8795 &
curl -s localhost:8795/api/mic/settings
curl -s -X POST 'localhost:8795/api/mic/deepvqe/enabled?enabled=true'
```

Stop it by its listening port (NOT `pkill -f`, which also matches your own shell):

```bash
PID=$(ss -ltnp | grep ':8795' | grep -oE 'pid=[0-9]+' | head -1 | cut -d= -f2); kill "$PID"
```

Campaign scaffolding — not part of the app, not shipped.
