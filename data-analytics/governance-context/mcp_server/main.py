import os
import uvicorn
from google.adk.cli.fast_api import get_fast_api_app

# Use the directory containing main.py as the ADK agent discovery root.
AGENT_DIR = os.path.dirname(os.path.abspath(__file__))

# Build the FastAPI web service with the built-in ADK developer UI enabled.
app = get_fast_api_app(
    agents_dir=AGENT_DIR,
    web=True,
)

if __name__ == "__main__":
    # Bind to the PORT provided by Cloud Run or default to 8080 locally.
    port = int(os.environ.get("PORT", 8080))
    uvicorn.run(app, host="0.0.0.0", port=port)
