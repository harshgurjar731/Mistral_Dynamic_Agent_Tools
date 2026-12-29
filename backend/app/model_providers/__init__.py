"""
Models from other providers, usable wherever a Mistral model is.

A platform admin connects a provider (its key, the models to offer, and the
workspaces that get them) on Settings → AI models. Its models are then named
``prefix:model`` (``openai:gpt-5``) and appear in every model list of those
workspaces.

* :mod:`.kinds` — the providers offered, and reading their model lists;
* :mod:`.store` — the saved connections, and which one a name belongs to;
* :mod:`.adapter` — the wire formats (shared with the Tool Service);
* :mod:`.transport` — sends a chat call to the provider its model belongs to.
"""
