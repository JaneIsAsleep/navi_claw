import json
from pathlib import Path

import pytest

from navi.gateway import Gateway


ROOT = Path(__file__).resolve().parents[3]
URLS = {"messages": "https://gateway.example/v1/messages", "chat_completions": "https://gateway.example/v1/chat/completions"}


def test_named_connections_keep_keys_models_and_protocols_separate(tmp_path):
    g = Gateway(ROOT, tmp_path)
    first = g.settings.update({"endpoint_urls": URLS, "endpoint_name": "Campus DeepSeek", "api_key": "synthetic-key-a",
                               "model": "deepseek-v4-flash", "protocol": "messages"})
    first_config = g.job_config()
    second = g.settings.update({"endpoint_urls": URLS, "endpoint_name": "Campus OpenAI", "api_key": "synthetic-key-b",
                                "model": "gpt-example", "protocol": "chat_completions"})
    assert first['endpoint_id'] != second['endpoint_id']
    assert g.settings.api_key(first_config) == 'synthetic-key-a'
    assert g.settings.api_key() == 'synthetic-key-b'
    assert 'synthetic-key' not in json.dumps(second)
    restored = Gateway(ROOT, tmp_path)
    selected = restored.settings.update({'endpoint_id': first['endpoint_id']})
    assert (selected['model'], selected['protocol']) == ('deepseek-v4-flash', 'messages')
    assert restored.settings.api_key() == 'synthetic-key-a'
    repeated = restored.settings.update({'endpoint_urls': URLS, 'endpoint_name': 'Campus OpenAI'})
    assert repeated['endpoint_id'] == second['endpoint_id']
    assert len(repeated['endpoint_profiles']) == 2
    assert (repeated['model'], repeated['protocol']) == ('gpt-example', 'chat_completions')
    assert restored.settings.api_key() == 'synthetic-key-b'
    restored.settings.delete_endpoint(first['endpoint_id'])
    assert restored.settings.api_key() == 'synthetic-key-b'
    assert restored.settings.api_key(first_config) == ''


def test_connection_explicit_model_override_and_name_collision(tmp_path):
    g = Gateway(ROOT, tmp_path)
    a = g.settings.update({'endpoint_urls': URLS, 'endpoint_name': 'A', 'model': 'model-a'})
    g.settings.update({'endpoint_urls': URLS, 'endpoint_name': 'B', 'model': 'model-b'})
    with pytest.raises(ValueError, match='已有'):
        g.settings.update({'endpoint_name': 'A'})
    selected = g.settings.update({'endpoint_id': a['endpoint_id'], 'model': 'model-updated'})
    assert selected['model'] == 'model-updated'
    assert next(row for row in selected['endpoint_profiles'] if row['id'] == a['endpoint_id'])['model'] == 'model-updated'
    with pytest.raises(ValueError):
        g.settings.update({'endpoint_name': 'name\nwith newline'})
