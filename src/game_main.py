"""독립 실행: uvicorn game_main:app --app-dir src --port 8001."""

from game_server.app import create_app

app = create_app()
