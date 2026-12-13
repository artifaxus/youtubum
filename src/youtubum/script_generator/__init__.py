"""script-generator: план → главы сценария (Claude) → озвучка глав (Gemini TTS).

Читает project.json, пишет script/plan.md, script/plan.json, script/chNN.md,
audio/chNN.wav и отмечает этапы plan, script, voice. Команды: `youtubum script ...`.
"""
