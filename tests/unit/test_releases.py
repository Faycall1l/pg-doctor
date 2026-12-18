import pytest

from pgdoctor.core.release import Release
from pgdoctor.core.versions import PgVersion
from pgdoctor.fetch.releases import (
    add_releases,
    list_releases,
    parse_ls_remote,
    select_releases,
)

LS_REMOTE = """\
d31084e9d1118b25fd16580d9d8c2924b5740dff\trefs/tags/PG95-1_01
1111111111111111111111111111111111111111\trefs/tags/REL9_6_0
2222222222222222222222222222222222222222\trefs/tags/REL9_6_24
3333333333333333333333333333333333333333\trefs/tags/REL9_6_BETA1
4444444444444444444444444444444444444444\trefs/tags/REL_10_0
5555555555555555555555555555555555555555\trefs/tags/REL_10_1
6666666666666666666666666666666666666666\trefs/tags/REL_10_23
7777777777777777777777777777777777777777\trefs/tags/REL_17_RC1
8888888888888888888888888888888888888888\trefs/tags/REL_19_0
aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa\trefs/tags/REL_19_0^{}

"""


def v(s: str) -> PgVersion:
    return PgVersion.parse(s)


def test_parse_keeps_final_releases_in_version_order() -> None:
    tags = [r.tag for r in parse_ls_remote(LS_REMOTE)]
    assert tags == ["REL9_6_0", "REL9_6_24", "REL_10_0", "REL_10_1", "REL_10_23", "REL_19_0"]


def test_peeled_commit_wins_for_annotated_tags() -> None:
    by_tag = {r.tag: r for r in parse_ls_remote(LS_REMOTE)}
    assert by_tag["REL_19_0"].commit == "a" * 40
    assert by_tag["REL_10_0"].commit == "4" * 40


def test_select_first_and_last_of_each_major() -> None:
    chosen = select_releases(parse_ls_remote(LS_REMOTE), since=v("9.6"))
    assert [r.tag for r in chosen] == ["REL9_6_0", "REL9_6_24", "REL_10_0", "REL_10_23", "REL_19_0"]


def test_select_every_minor() -> None:
    chosen = select_releases(parse_ls_remote(LS_REMOTE), since=v("10"), every_minor=True)
    assert [r.tag for r in chosen] == ["REL_10_0", "REL_10_1", "REL_10_23", "REL_19_0"]


def test_since_is_rounded_down_to_its_major() -> None:
    chosen = select_releases(parse_ls_remote(LS_REMOTE), since=v("10.5"))
    assert chosen[0] == Release(v("10.0"), "REL_10_0", "4" * 40)


@pytest.mark.network
def test_live_tag_list() -> None:
    releases = list_releases()
    tags = {r.tag for r in releases}
    assert {"REL9_6_24", "REL_17_2"} <= tags
    assert all(len(r.commit) == 40 for r in releases)


def test_added_releases_keep_the_pinned_ones() -> None:
    available = parse_ls_remote(LS_REMOTE)
    pinned = select_releases(available, since=v("9.6"))
    extra = sorted(set(available) - set(pinned))[0]
    merged = add_releases(pinned, available, [extra.version, pinned[0].version])
    assert merged == sorted([*pinned, extra])
    with pytest.raises(ValueError, match="no release tag"):
        add_releases(pinned, available, [v("99.1")])
