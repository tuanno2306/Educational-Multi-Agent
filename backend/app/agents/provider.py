"""Route structured model requests to the configured provider."""

from app.agents import gemini, nemotron, openrouter

# Both providers report malformed response envelopes through this exception.
ModelResponseError = gemini.ModelResponseError
model_error_detail = gemini.model_error_detail


async def generate_json(client, settings, **kwargs):
    if getattr(settings, "llm_provider", "gemini") == "openrouter":
        return await openrouter.generate_json(client, settings, **kwargs)
    if getattr(settings, "llm_provider", "gemini") != "nvidia":
        return await gemini.generate_json(client, settings, **kwargs)
    try:
        return await nemotron.generate_json(client, settings, **kwargs)
    except nemotron.ModelResponseError as exc:
        raise ModelResponseError(str(exc)) from exc
