"""Fornitore via CLI Claude Code (login claude.ai con abbonamento): gira in locale, senza API a consumo."""
import json
import os
import subprocess
import tempfile

from .base import ProviderError

DEFAULT_MODEL = 'claude-haiku-5-5'


def ensure_subscription(binary='claude', runner=subprocess.run) -> None:
    """Solo login claude.ai della CLI: ValueError con configurazioni API o senza abbonamento."""
    if any(os.environ.get(key) for key in ('ANTHROPIC_API_KEY', 'ANTHROPIC_AUTH_TOKEN',
            'ANTHROPIC_BASE_URL', 'CLAUDE_CODE_USE_BEDROCK', 'CLAUDE_CODE_USE_VERTEX', 'CLAUDE_CODE_USE_FOUNDRY')):
        raise ValueError('Configurazione API presente: richiesto login Claude con abbonamento')
    status = runner([binary, '--setting-sources', '', 'auth', 'status', '--json'],
                    text=True, capture_output=True, timeout=30)
    auth = json.loads(status.stdout) if status.returncode == 0 else {}
    if not auth.get('loggedIn') or auth.get('authMethod') != 'claude.ai' or auth.get('apiProvider', 'firstParty') != 'firstParty':
        raise ValueError('Richiesto login Claude Code con abbonamento: eseguire claude auth login')


class ClaudeCliProvider:
    name = 'claude-cli'

    def __init__(self, settings: dict, runner=subprocess.run):
        self.binary = settings.get('binary') or os.environ.get('CLAUDE_BIN', 'claude')
        self.model = settings.get('model', DEFAULT_MODEL)
        self.runner = runner

    def ask(self, instructions: str, text: str, schema: dict) -> dict:
        try:
            ensure_subscription(self.binary, self.runner)
        except ValueError as error:
            raise ProviderError(str(error)) from error
        except (OSError, subprocess.SubprocessError) as error:
            raise ProviderError('Claude Code non disponibile: controllare installazione e login') from error
        command = [self.binary, '-p', '--model', self.model, '--output-format', 'json',
                   '--json-schema', json.dumps(schema),
                   '--tools', '', '--strict-mcp-config', '--mcp-config', '{"mcpServers":{}}',
                   '--setting-sources', '', '--disable-slash-commands', '--no-session-persistence',
                   '--system-prompt', instructions]
        # Empty working directory avoids project hooks/context; normal OAuth login remains available.
        with tempfile.TemporaryDirectory(prefix='money-ledger-classify-') as cwd:
            result = self.runner(command, input=text, text=True, capture_output=True, timeout=180, cwd=cwd)
        if result.returncode:
            raise ProviderError('Claude Code non disponibile: controllare login, limiti e versione CLI')
        try:
            envelope = json.loads(result.stdout)
        except ValueError:
            raise ProviderError('Risposta della CLI non valida') from None
        if envelope.get('is_error'):
            raise ProviderError('Errore Claude Code: controllare login e limiti abbonamento')
        output = envelope.get('structured_output')
        if not isinstance(output, dict):
            raise ProviderError('Output strutturato Claude assente')
        return output
