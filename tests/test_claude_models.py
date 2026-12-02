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


def test_a_passed_on_token_reads_that_logins_catalog_not_the_orgs(tmp_path, monkeypatch):
    import hashlib
    (tmp_path/'.claude.json').write_text(json.dumps({'oauthAccount': {'organizationUuid': 'org1'}}))
    cache = tmp_path/'cache'/'model-catalog'
    cache.mkdir(parents=True)
    (cache/'org1-abc-cc.json').write_text(models('claude-opus-5-5', 'claude-mythos-5-2'))
    monkeypatch.setenv('CLAUDE_CODE_OAUTH_TOKEN', 'secret')
    monkeypatch.setenv('FRONTIER_PASS_ENV', 'CLAUDE_CODE_OAUTH_TOKEN')
    assert claude_models(tmp_path) == []  # Never offer the org's models to a token whose catalog is unknown.
    (cache/f"tok-{hashlib.sha256(b'secret').hexdigest()[:12]}-cc.json").write_text(models('claude-opus-5-5'))
    assert claude_models(tmp_path) == ['claude-opus-5-5']
    monkeypatch.delenv('FRONTIER_PASS_ENV')  # Set but not passed on: the agents use the org login.
    assert claude_models(tmp_path) == ['claude-opus-5-5', 'claude-mythos-5-2']
