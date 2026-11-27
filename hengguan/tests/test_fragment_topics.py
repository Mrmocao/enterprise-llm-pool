from hg.fragment_topics import fragment_items, visible_fragment


def test_preview_excludes_client_headers_and_masked_credentials():
    assert visible_fragment("# Files mentioned by the***…") == ""
    assert visible_fragment("## Memory Writing Agent:***…") == ""
    assert visible_fragment("<in-app-browser-context ***…") == ""
    assert visible_fragment("***…") == ""
    assert visible_fragment("核对留存率\n\nYou are Cod***…") == "核对留存率"
    assert "example.com" not in visible_fragment("请联系 qa@example.com***…")


def test_same_visible_fragment_keeps_all_covered_origins_and_dates():
    def row(number, state="candidate"):
        day = "2026-11-0" + str(number)
        return dict(state=state, text="核对月流水变化***…", count=2, first=day, last=day,
                    platform="A", event_id=number, origins=[["A",number],["B",number]])
    items = fragment_items([row(3), row(2), row(1,"ready")])
    assert len(items) == 1
    assert items[0]["count"] == 4
    assert items[0]["origins"] == [["A",3],["B",3],["A",2],["B",2]]
    assert (items[0]["first"],items[0]["last"]) == ("2026-11-02","2026-11-03")
