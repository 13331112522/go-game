# Go Game Online (Python)

## Quick start

1. Create a virtualenv and install deps:
   - `pip install -r requirements.txt`
2. Run server:
   - `uvicorn server.main:app --reload --host 0.0.0.0 --port 8000`
3. Open in browser:
   - `http://localhost:8000`

## Deployment (free)

Render blueprint is included in `render.yaml`. It supports auto-deploy on push.
Start command used by Render:
`uvicorn server.main:app --host 0.0.0.0 --port $PORT`

## Rules (current)
- 19x19 board, alternating turns.
- Capture by removing groups with zero liberties.
- Ko rule enabled (simple ko).
- Two consecutive passes end the game.
- Scoring: captures + current territory (empty regions fully surrounded by one color).
- Resign supported.
- Restart requires both players to confirm.
- Spectators can join rooms without affecting the game.

## Notes
- WebSocket lobby + game rules are under construction.
- Next steps: implement Go rules and game-state sync.
