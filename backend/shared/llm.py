"""Model lookup. Every model runs on Amazon Bedrock (see bedrock.py), so no model API keys
are needed: the Lambda role, or your AWS profile locally, signs each call.

The models a user can pick, their labels and their Bedrock IDs are in config.MODEL_OPTIONS.
"""

from __future__ import annotations

from agents import Model
from agents.exceptions import UserError

from backend.shared.bedrock import BedrockConverseModel
from backend.shared.config import MODELS_BY_ID


def get_model(model_name: str) -> Model:
    option = MODELS_BY_ID.get(model_name)
    if option is None:
        raise UserError(f"Unknown model {model_name!r}; add it to MODEL_OPTIONS in backend/shared/config.py")
    return BedrockConverseModel(option)
