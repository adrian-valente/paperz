"""paperz backend package."""

import os

# LiteLLM calls ``dotenv.load_dotenv()`` on import unless LITELLM_MODE is PRODUCTION. Its search
# walks up from LiteLLM's install directory, so in a checkout (backend/.venv) it finds the repo's
# ``.env`` and copies every secret in it into ``os.environ`` -- which also leaks the developer's
# settings into tests. paperz reads its configuration through pydantic-settings only, so LiteLLM
# must never load dotenv files. Set here, before any module can import litellm.
os.environ.setdefault("LITELLM_MODE", "PRODUCTION")
# Use the price table bundled with the installed LiteLLM instead of fetching it from GitHub at
# import time (no network calls at import, reproducible costs).
os.environ.setdefault("LITELLM_LOCAL_MODEL_COST_MAP", "True")
# Read by LiteLLM at import time (see paperz.llm for the rationale): quiet logging, and no hidden
# OpenAI-SDK retries on the Mistral embedding path (paperz.llm owns the single retry policy).
os.environ.setdefault("LITELLM_LOG", "ERROR")
os.environ.setdefault("DEFAULT_MAX_RETRIES", "0")
