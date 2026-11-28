"""The ``/collections`` page: form <-> filter, the preview, save and export.

Synthetic corpus only: 20 std maps with chosen numbers (sr 3.0..12.5, two
difficulties per set), so every expectation is a number the test picked.
"""
from __future__ import annotations

import json

import pytest
from test_recommend import map_row

from osu_critique import collection_export, filters, index, library, tags
from osu_critique.web import builder

fastapi = pytest.importorskip("fastapi", reason="web extra not installed")
pytest.importorskip("httpx", reason="TestClient needs httpx")
from fastapi.testclient import TestClient  # noqa: E402

from osu_critique.web.app import create_app  # noqa: E402


def md5(i):
    return f"{i:032x}"


@pytest.fixture
def out(tmp_path, monkeypatch):
    monkeypatch.setattr(index._MapResolver, "_build", lambda self: {})
    conn = index.connect(index.db_path(tmp_path))
    try:
        for i in range(20):
            feats = map_row(
                md5(i), sr=3.0 + 0.5 * i, length_ms=30_000 + 5_000 * i,
                set_id=100 + i // 2, sustained_share=i / 20, bpm=100.0 + 5 * i,
                rank_status="loved" if i % 5 == 0 else "ranked")
            library.upsert(conn, feats, mtime=1.0, size=1)
        conn.commit()
        tags.refresh(conn, tmp_path)
    finally:
        conn.close()
    return tmp_path


@pytest.fixture
def client(out):
    return TestClient(create_app(outdir=out, index_on_boot=False),
                      follow_redirects=False)


class Form(dict):
    """The two methods the builder asks of a request form."""
    def getlist(self, k):
        v = self.get(k, [])
        return list(v) if isinstance(v, (list, tuple)) else [v]


def state(**kw):
    base = {"name": "x", "t_tag": [], "t_op": [], "t_val": [], "s_stat": [],
            "s_op": [], "s_a": [], "s_b": []}
    base.update(kw)
    return builder.parse_form(Form(base))


# ----------------------------------------------------------------- builder --

def test_a_form_becomes_the_filter_it_says():
    st = state(t_tag=["streamy", "short"], t_op=["yes", "gte"], t_val=["", "50"],
               s_stat=["sr", "length_ms", "sr"], s_op=["between", "lte", "comfort"],
               s_a=["4", "90", "-0.5"], s_b=["6", "", "0.5"],
               status=["ranked", "loved"], played="no", dedupe="1")
    assert builder.to_filter(st) == {"all": [
        {"tag": "streamy", "is": True}, {"tag": "short", "gte": 0.5},
        {"stat": "sr", "between": [4, 6]}, {"stat": "length_ms", "lte": 90000},
        {"stat": "sr", "around_comfort": [-0.5, 0.5]},
        {"status": ["ranked", "loved"]}, {"played": False},
        {"set_dedupe": "best"}]}


def test_match_any_keeps_dedupe_outside_the_any():
    st = state(t_tag=["streamy", "jumpy"], t_op=["yes", "yes"], t_val=["", ""],
               match="any", dedupe="1")
    flt = builder.to_filter(st)
    assert flt == {"all": [{"any": [{"tag": "streamy", "is": True},
                                    {"tag": "jumpy", "is": True}]},
                           {"set_dedupe": "best"}]}
    filters.validate(flt)


def test_no_condition_means_no_filter():
    assert builder.to_filter(state(dedupe="1")) is None


@pytest.mark.parametrize("kw, msg", [
    (dict(t_tag=["streamy"], t_op=["gte"], t_val=["abc"]), "not a number"),
    (dict(t_tag=["streamy"], t_op=["gte"], t_val=["150"]), "0 to 100"),
    (dict(t_tag=["bpm_band"], t_op=["is"], t_val=[""]), "type the label"),
    (dict(s_stat=["bpm"], s_op=["comfort"], s_a=["0"], s_b=["1"]), "only applies"),
    (dict(s_stat=["sr"], s_op=["between"], s_a=["6"], s_b=["4"]), "above high"),
    (dict(s_stat=["sr"], s_op=["gte"], s_a=[""]), "not a number"),
])
def test_bad_rows_say_which_row(kw, msg):
    with pytest.raises(builder.BuilderError, match=msg):
        builder.to_filter(state(**kw))


def test_saved_filters_round_trip_through_the_form():
    flt = {"all": [{"tag": "streamy", "gte": 0.75},
                   {"stat": "length_ms", "between": [45000, 120000]},
                   {"stat": "sr", "around_comfort": [-0.5, 0.5]},
                   {"status": ["ranked"]}, {"played": True},
                   {"set_dedupe": "best"}]}
    st = builder.from_filter(flt, "n", "n", "tag:streamy:desc")
    assert st is not None and not st["advanced"]
    assert st["stat_rows"][0] == {"stat": "length_ms", "op": "between",
                                  "a": "45", "b": "120"}
    assert builder.to_filter(st) == flt
    assert builder.sort_spec(st) == "tag:streamy:desc"


def test_a_hand_ordered_filter_still_round_trips():
    flt = {"all": [{"set_dedupe": "best"}, {"status": ["loved"]},
                   {"tag": "short", "is": True}]}
    assert builder.from_filter(flt) is not None


@pytest.mark.parametrize("flt", [
    {"any": [{"tag": "streamy", "is": True}]},
    {"all": [{"not": {"tag": "streamy", "is": True}}]},
    {"all": [{"stat": "bpm", "in": [180, 200]}]},
    {"all": [{"relax_only": True}]},
    {"all": [{"tag": "streamy", "gte": 0.5, "lte": 0.9}]},
    {"all": [{"any": [{"tag": "short", "is": True}]}, {"played": True}]},
    {"all": [{"set_dedupe": "all"}, {"played": True}]},
])
def test_what_the_form_cannot_draw_is_advanced(flt):
    assert builder.from_filter(flt) is None


def test_the_name_is_never_trimmed_or_invented():
    assert state(name="  keep  ")["name"] == "  keep  "
    with pytest.raises(filters.FilterError, match="leading or trailing"):
        filters.check_name("  keep  ")
    # whatever the page accepts, the export accepts
    for ok in ("Mid streams", "ünï 🎯", "a/b"):
        assert collection_export._check_name(filters.check_name(ok)) == ok


# -------------------------------------------------------------- sidecars --

def test_save_collection_refuses_overwrite_dup_names_and_reserved_ids(out):
    flt = {"all": [{"status": ["ranked"]}]}
    path = filters.save_collection(out, "a", "Alpha", flt, "sr:desc")
    assert json.loads(path.read_text()) == {"name": "Alpha", "sort": "sr:desc",
                                            "filter": flt}
    with pytest.raises(filters.FilterError, match="exists"):
        filters.save_collection(out, "a", "Alpha", flt)
    with pytest.raises(filters.FilterError, match="already uses the name"):
        filters.save_collection(out, "b", "Alpha", flt)
    filters.save_collection(out, "a", "Alpha 2", flt, overwrite=True)
    for bad in ("tags", "new", "Bad Id", ""):
        with pytest.raises(filters.FilterError, match="usable id"):
            filters.save_collection(out, bad, "N", flt)
    with pytest.raises(filters.FilterError):
        filters.save_collection(out, "c", "C", {"all": [{"tag": "zzz", "is": True}]})
    assert not (out / "filters" / "c.json").exists()
    assert filters.slug("Mid  Streams (v2)!") == "mid-streams-v2"


# ------------------------------------------------------------------- pages --

def q(**kw):
    kw.setdefault("f", "1")
    return kw


def test_empty_list_invites_the_first_collection(client):
    page = client.get("/collections")
    assert page.status_code == 200
    assert 'href="/collections/new"' in page.text
    assert 'href="/collections" aria-current="page"' in page.text


def test_preview_counts_orders_and_shows_tag_chips(client):
    page = client.get("/collections/new", params=q(
        name="x", t_tag="streamy", t_op="gte", t_val="50",
        s_stat="sr", s_op="gte", s_a="4", sort_key="sr", sort_dir="desc", dedupe="1"))
    assert page.status_code == 200
    # sr >= 4 and streamy >= .5 -> maps 11..19, one per set, best sr first
    assert "<b>5</b> maps" in page.text or "<b>4</b> maps" in page.text
    assert page.text.index(md5(19)) < page.text.index(md5(17))
    assert "streamy " in page.text and "one per set" in page.text
    # the preview is the evaluator's list, not a second implementation
    conn = index.open_readonly(client.app.state.outdir)
    want = filters.evaluate(conn, client.app.state.outdir, {"all": [
        {"tag": "streamy", "gte": 0.5}, {"stat": "sr", "gte": 4},
        {"set_dedupe": "best"}]}, sort="sr:desc")
    conn.close()
    for m in want["maps"]:
        assert m["beatmap_md5"] in page.text
    assert f"<b>{want['n']}</b>" in page.text


def test_preview_shows_only_a_few_cards_but_counts_them_all(client):
    page = client.get("/collections/new", params=q(
        name="x", s_stat="sr", s_op="gte", s_a="3"))
    assert "<b>20</b> maps" in page.text
    assert page.text.count('class="pv-title"') == 10
    assert "First 10 of 20" in page.text


def test_a_bad_condition_is_an_error_not_an_empty_list(client):
    page = client.get("/collections/new", params=q(
        t_tag="streamy", t_op="gte", t_val="lots"))
    assert page.status_code == 200
    assert "not a number" in page.text and 'class="pv-list"' not in page.text
    # comfort with no play history is the evaluator's error, shown as is
    page = client.get("/collections/new", params=q(
        s_stat="sr", s_op="comfort", s_a="-1", s_b="1"))
    assert "comfort" in page.text and 'class="banner bad"' in page.text


def test_more_rows_button_adds_a_blank_row(client):
    base = client.get("/collections/new").text.count('name="t_tag"')
    more = client.get("/collections/new", params=q(add="tag")).text.count('name="t_tag"')
    assert more == base + 1


def save(client, **kw):
    data = {"name": "Mid streams", "t_tag": "streamy", "t_op": "gte", "t_val": "50",
            "sort_key": "sr", "sort_dir": "desc", "dedupe": "1"}
    data.update(kw)
    return client.post("/collections/save", data=data)


def test_save_writes_the_exact_typed_name_and_redirects(client, out):
    r = save(client)
    assert r.status_code == 303 and r.headers["location"] == "/collections/mid-streams?saved=1"
    doc = json.loads((out / "filters" / "mid-streams.json").read_text())
    assert doc == {"name": "Mid streams", "sort": "sr:desc", "filter": {"all": [
        {"tag": "streamy", "gte": 0.5}, {"set_dedupe": "best"}]}}
    page = client.get(r.headers["location"])
    assert page.status_code == 200 and "Saved." in page.text
    assert 'value="Mid streams"' in page.text
    assert "mid-streams.json" in page.text
    assert 'action="/collections/mid-streams/export"' in page.text
    lst = client.get("/collections").text
    assert "Mid streams" in lst and "not exported" in lst


@pytest.mark.parametrize("kw, msg", [
    (dict(name=""), "a collection needs a name"),
    (dict(name=" Mid"), "leading or trailing"),
    (dict(t_tag="", t_op="yes", t_val=""), "at least one condition"),
    (dict(name="日本語"), "no usable file id"),
])
def test_save_refuses_and_keeps_the_form(client, out, kw, msg):
    r = save(client, **kw)
    assert r.status_code == 400 and msg in r.text
    assert not list((out / "filters").glob("*.json")) if (out / "filters").exists() else True


def test_unicode_name_with_a_typed_file_id(client, out):
    r = save(client, name="日本語", new_id="nihongo")
    assert r.status_code == 303
    assert json.loads((out / "filters" / "nihongo.json").read_text())["name"] == "日本語"


def test_saving_over_another_name_or_id_is_refused(client, out):
    assert save(client).status_code == 303
    again = save(client)                     # same name -> same slug
    assert again.status_code == 400 and "exists" in again.text
    other = save(client, new_id="other")     # same name, other file
    assert other.status_code == 400 and "already uses the name" in other.text


def test_editing_saves_in_place_and_flags_unsaved_changes(client, out):
    save(client)
    page = client.get("/collections/mid-streams", params=q(
        id="mid-streams", name="Mid streams", t_tag="streamy", t_op="gte",
        t_val="60", sort_key="sr", sort_dir="desc", dedupe="1"))
    assert "Unsaved changes" in page.text and "<button type=\"button\" disabled" in page.text
    r = client.post("/collections/save", data={
        "id": "mid-streams", "name": "Mid streams v2", "t_tag": "streamy",
        "t_op": "gte", "t_val": "60", "sort_key": "sr", "sort_dir": "desc"})
    assert r.status_code == 303
    doc = json.loads((out / "filters" / "mid-streams.json").read_text())
    assert doc["name"] == "Mid streams v2" and doc["filter"]["all"][0]["gte"] == 0.6
    assert len(list((out / "filters").glob("*.json"))) == 1


def test_an_advanced_filter_is_kept_as_saved(client, out):
    flt = {"all": [{"not": {"tag": "streamy", "is": True}}, {"status": ["ranked"]}]}
    filters.save_collection(out, "adv", "Advanced", flt, "sr:asc")
    page = client.get("/collections/adv")
    assert page.status_code == 200 and "more than the builder can draw" in page.text
    assert '&#34;not&#34;' in page.text and 'name="adv"' in page.text
    r = client.post("/collections/save", data={
        "id": "adv", "adv": "1", "name": "Advanced renamed", "sort_key": "sr",
        "sort_dir": "desc", "t_tag": "short", "t_op": "yes"})
    assert r.status_code == 303
    doc = json.loads((out / "filters" / "adv.json").read_text())
    assert doc["filter"] == flt and doc["name"] == "Advanced renamed"


def test_unknown_or_reserved_ids_are_404(client):
    assert client.get("/collections/nope").status_code == 404
    assert client.get("/collections/tags").status_code == 404
    assert client.post("/collections/nope/export").status_code == 404
    assert client.get("/collections/exports/v0001_2026-01-01").status_code == 404
    assert client.get("/collections/exports/..%2Fx").status_code == 404


# ------------------------------------------------------------------ export --

def test_export_writes_a_version_and_shows_the_import_steps(client, out):
    save(client)
    r = client.post("/collections/mid-streams/export")
    assert r.status_code == 303
    folder = r.headers["location"].rsplit("/", 1)[1]
    assert folder.startswith("v0001_")
    base = out / "collections" / "exports" / folder
    assert (base / "collection.db").is_file() and (base / "Songs").is_dir()
    names = [n for n, _ in collection_export.read_collection_db(
        (base / "collection.db").read_bytes())]
    assert names == ["Mid streams"]
    page = client.get(r.headers["location"])
    assert page.status_code == 200
    assert "Run setup wizard" in page.text and "Collections only" in page.text
    assert str(base) in page.text and "Mid streams" in page.text
    assert not (out / "client.realm").exists()


def test_export_without_changes_writes_nothing_and_says_so(client, out):
    save(client)
    client.post("/collections/mid-streams/export")
    r = client.post("/collections/mid-streams/export")
    assert r.status_code == 303 and r.headers["location"].endswith("?note=unchanged")
    assert len(list((out / "collections" / "exports").glob("v*"))) == 1
    assert "Nothing changed" in client.get(r.headers["location"]).text
    assert "in v0001" in client.get("/collections").text


def test_each_export_carries_the_collections_already_exported(client, out):
    save(client)                                    # A
    save(client, name="Loved", t_tag="short", t_op="yes", t_val="", dedupe="")
    client.post("/collections/mid-streams/export")
    r = client.post("/collections/loved/export")    # B, with A carried over
    base = out / "collections" / "exports" / r.headers["location"].rsplit("/", 1)[1]
    names = sorted(n for n, _ in collection_export.read_collection_db(
        (base / "collection.db").read_bytes()))
    assert names == ["Loved", "Mid streams"]
    man = json.loads((base / "manifest.json").read_text())
    assert {c["name"]: c["new"] for c in man["collections"]} == {
        "Loved": True, "Mid streams": False}


def test_changed_filter_is_badged_and_dropped_maps_are_listed(client, out):
    save(client)
    client.post("/collections/mid-streams/export")
    client.post("/collections/save", data={
        "id": "mid-streams", "name": "Mid streams", "t_tag": "streamy",
        "t_op": "gte", "t_val": "90", "sort_key": "sr", "sort_dir": "desc",
        "dedupe": "1"})
    assert "changed since export" in client.get("/collections").text
    r = client.post("/collections/mid-streams/export")
    page = client.get(r.headers["location"]).text
    assert "remove by hand" in page and "v0002_" in r.headers["location"]


def test_export_of_an_empty_selection_is_refused_with_the_reason(client, out):
    save(client, t_val="100", name="Nothing")
    r = client.post("/collections/nothing/export")
    assert r.status_code == 400 and "selects no maps" in r.text
    assert not (out / "collections" / "exports").exists()


def test_page_without_an_index_is_the_empty_state(tmp_path):
    page = TestClient(create_app(outdir=tmp_path, index_on_boot=False)).get("/collections")
    assert page.status_code == 200 and "osu-critique" in page.text
