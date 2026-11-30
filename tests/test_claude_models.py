import json

from backend.maintenance import claude_models


def models(*ids):
    return json.dumps({'catalog': {'config': {'models': [{'id': i} for i in ids]}}})


def test_claude_models_reads_the_signed_in_orgs_catalog(tmp_path):
    (tmp_path/'.claude.json').write_text(json.dumps({'oauthAccount': {'organizationUuid': 'org1'}}))
    cache = tmp_path/'cache'/'model-catalog'
    cache.mkdir(parents=True)
    (cache/'org1-abc-cc.json').write_text(models('claude-opus-5-5', 'claude-mythos-5-2'))
    (cache/'other-abc-cc.json').write_text(models('claude-sonnet-5'))
    assert claude_models(tmp_path) == ['claude-opus-5-5', 'claude-mythos-5-2']
    assert claude_models(tmp_path/'missing') == []
