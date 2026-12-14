"""Validated runtime configuration, independent of the installation directory."""
import json
import os
from pathlib import Path

SUPPORTED_SOURCES = (
    'pubmed',
    'europepmc',
    'crossref',
    'openalex',
    'semanticscholar',
    'scopus',
    'embase',
)

INSTITUTION_PRESET_IDS = ('', 'xjtu', 'custom')

SECRET_KEYS = (
    'ncbi_api_key',
    'elsevier_api_key',
    'elsevier_insttoken',
    'scopus_api_key',
    'embase_api_key',
    's2_api_key',
    'openalex_api_key',
)

DEFAULTS = {
    'state': '.literature',
    'output_dir': 'outputs',
    'pdf_dir': 'pdfs',
    'source': 'pubmed',
    'timeout': 30,
    'retries': 2,
    'cache_ttl': 86400,
    'offline': False,
    'email': '',
    'ncbi_api_key': '',
    'elsevier_api_key': '',
    'elsevier_insttoken': '',
    'scopus_api_key': '',
    'embase_api_key': '',
    's2_api_key': '',
    'openalex_api_key': '',
    'institution_preset': '',
    'institution_name': '',
    'institution_proxy_prefix': '',
    'institution_search_url': '',
    'journal_metrics': None,
}

ENV_MAP = {
    'email': 'LITERATURE_EMAIL',
    'ncbi_api_key': 'NCBI_API_KEY',
    'elsevier_api_key': 'ELSEVIER_API_KEY',
    'elsevier_insttoken': 'ELSEVIER_INSTTOKEN',
    'scopus_api_key': 'SCOPUS_API_KEY',
    'embase_api_key': 'EMBASE_API_KEY',
    's2_api_key': 'S2_API_KEY',
    'openalex_api_key': 'OPENALEX_API_KEY',
}


def load_config(path=None):
    config = dict(DEFAULTS)
    path = path or os.environ.get('LITERATURE_CONFIG')
    if path:
        path = Path(path).expanduser().resolve()
        supplied = json.loads(path.read_text(encoding='utf-8-sig'))
        if not isinstance(supplied, dict) or set(supplied) - set(DEFAULTS):
            raise ValueError('Configuration must be an object containing supported settings only.')
        config.update(supplied)
        for key in ('state', 'output_dir', 'pdf_dir', 'journal_metrics'):
            if supplied.get(key):
                value = Path(supplied[key]).expanduser()
                config[key] = str(value if value.is_absolute() else path.parent / value)
    if config['source'] not in SUPPORTED_SOURCES:
        raise ValueError(f"Configuration source must be one of: {', '.join(SUPPORTED_SOURCES)}.")
    if config['institution_preset'] not in INSTITUTION_PRESET_IDS:
        raise ValueError(f"institution_preset must be one of: {', '.join(repr(x) for x in INSTITUTION_PRESET_IDS)}.")
    for key, low, high in [('timeout', 1, 300), ('retries', 0, 10), ('cache_ttl', 0, 31536000)]:
        value = config[key]
        if isinstance(value, bool) or not isinstance(value, (int, float)) or not low <= value <= high:
            raise ValueError(f'Invalid configuration setting: {key}.')
    if not isinstance(config['retries'], int) or not isinstance(config['offline'], bool):
        raise ValueError('retries must be an integer and offline must be a boolean.')
    text_keys = (
        'state', 'output_dir', 'pdf_dir', 'email',
        'institution_preset', 'institution_name', 'institution_proxy_prefix', 'institution_search_url',
        *SECRET_KEYS,
    )
    for key in text_keys:
        if not isinstance(config[key], str):
            raise ValueError(f'Configuration {key} must be text.')
    if config['journal_metrics'] is not None and not isinstance(config['journal_metrics'], str):
        raise ValueError('journal_metrics must be a path or null.')
    for key, env_name in ENV_MAP.items():
        config[key] = os.environ.get(env_name, config[key])
    return config


def public_config(config):
    redacted = dict(config)
    for key in SECRET_KEYS:
        redacted[key] = '***' if config.get(key) else ''
    return redacted
