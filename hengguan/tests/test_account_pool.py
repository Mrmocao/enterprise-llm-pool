from hg.account_pool import dedupe_accounts


def test_dedupe_accounts_merges_cross_source_snapshots_and_keeps_instances():
    sources = [
        {"id": "s1", "name": "内网美术", "accounts": [
            {"id": "2", "name": "grok-001", "platform": "grok", "type": "oauth",
             "status": "active", "schedulable": True, "groups": ["研发"]},
            {"id": "3", "name": "same-label", "platform": "grok", "type": "apikey",
             "status": "active", "schedulable": True, "groups": []},
        ]},
        {"id": "s2", "name": "内网策划", "accounts": [
            {"id": "31", "name": " grok-001 ", "platform": "GROK", "type": "oauth",
             "status": "inactive", "schedulable": False, "groups": ["美术"]},
            {"id": "4", "name": "other", "platform": "grok", "type": "oauth",
             "status": "active", "schedulable": True, "groups": []},
        ]},
    ]

    rows = dedupe_accounts(sources)
    grok = next(row for row in rows if row["name"].strip() == "grok-001")

    assert len(rows) == 3
    assert grok["duplicateCount"] == 2
    assert grok["sourceIds"] == ["s1", "s2"]
    assert grok["accountIds"] == ["2", "31"]
    assert [item["source"] for item in grok["instances"]] == ["内网美术", "内网策划"]
    assert grok["schedulable"] is True
    assert grok["groups"] == ["研发", "美术"]
