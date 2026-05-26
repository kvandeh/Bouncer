import math
import sys
import os

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))
os.chdir(os.path.join(os.path.dirname(__file__), "..", "src"))

from api.modules.embeddings import centroid, cosine_similarity, deserialize, serialize
from api.modules.filter import (
    audio_match_score,
    build_reason,
    build_track_doc,
    tag_matches,
    tag_overlap_score,
)


def _make_track(artists="Black Sabbath", genres=None, tags=None, audio=None):
    import json as _json
    from types import SimpleNamespace

    return SimpleNamespace(
        artists=_json.dumps([artists] if isinstance(artists, str) else artists),
        genres=_json.dumps(genres or []),
        lastfm_tags=_json.dumps(tags or []),
        audio_features=_json.dumps(audio or {}),
        embedding=serialize([0.0] * 4),
        title="x",
        id="x",
    )


def _hard_filter(filters, track):
    from api.models.instruction import Instruction, _TrackView

    view = _TrackView(track)
    instruction = Instruction(
        prompt="", expanded_query="", hard_filters="{}", embedding=serialize([0.0] * 4)
    )
    return instruction._hard_filter_rejection(filters, view)


def test_cosine_similarity_identical():
    v = [1.0, 0.5, -0.3]
    assert math.isclose(cosine_similarity(v, v), 1.0, rel_tol=1e-6)


def test_cosine_similarity_orthogonal():
    a = [1.0, 0.0]
    b = [0.0, 1.0]
    assert math.isclose(cosine_similarity(a, b), 0.0, abs_tol=1e-6)


def test_cosine_similarity_empty():
    assert cosine_similarity([], [1.0]) == 0.0
    assert cosine_similarity([1.0], []) == 0.0


def test_serialize_roundtrip():
    vec = [0.1, -0.5, 0.9, 0.0]
    assert deserialize(serialize(vec)) == vec


def test_build_track_doc():
    doc = build_track_doc(
        "Heat Waves",
        ["Glass Animals"],
        ["indietronica", "modern rock"],
        ["indie", "chill", "sad"],
    )
    assert "Heat Waves" in doc
    assert "Glass Animals" in doc
    assert "indietronica" in doc
    assert "sad" in doc


def test_tag_matches_bidirectional():
    assert tag_matches("heavy metal", ["metal", "thrash metal"])
    assert tag_matches("metal", ["heavy metal"])


def test_tag_matches_alias_edm_electronic():
    assert tag_matches("edm", ["electronic", "dance pop"])
    assert tag_matches("electronic", ["edm", "house"])


def test_required_tag_overrides_exclude_genre():
    filters = {"exclude_genres": ["rock"], "required_tags": ["heavy metal"]}
    track = _make_track(genres=["rock", "metal", "heavy metal"])
    assert _hard_filter(filters, track) is None


def test_required_tag_bidirectional_match():
    filters = {"required_tags": ["heavy metal"]}
    track = _make_track(artists="Metallica", genres=["metal", "thrash metal"])
    assert _hard_filter(filters, track) is None


def test_required_tag_alias_edm_matches_electronic():
    filters = {"required_tags": ["edm"]}
    track = _make_track(artists="Calvin Harris", genres=["electronic", "dance pop"])
    assert _hard_filter(filters, track) is None


def test_ideal_tag_overrides_exclude_genre():
    filters = {"exclude_genres": ["rock"], "ideal_tags": ["psychedelic"]}
    track = _make_track(artists="Tame Impala", genres=["indie rock", "psychedelic"])
    assert _hard_filter(filters, track) is None


def test_excluded_artist_is_absolute():
    filters = {"required_tags": ["pop"], "excluded_artists": ["Drake"]}
    track = _make_track(artists="Drake", genres=["pop", "hip hop"])
    assert _hard_filter(filters, track) is not None
    assert "Drake" in _hard_filter(filters, track).reason


def test_required_artist_must_match():
    filters = {"required_artists": ["Tame Impala"]}
    track = _make_track(artists="Arctic Monkeys", genres=["indie rock"])
    assert _hard_filter(filters, track) is not None


def test_required_artist_passes_skips_exclude():
    filters = {"required_artists": ["Tame Impala"], "exclude_genres": ["rock"]}
    track = _make_track(artists="Tame Impala", genres=["indie rock", "psychedelic"])
    assert _hard_filter(filters, track) is None


def test_pure_vibe_applies_exclude_genres():
    filters = {"exclude_genres": ["country"], "ideal_tags": ["pop"]}
    track = _make_track(artists="Garth Brooks", genres=["country", "90s country"])
    assert _hard_filter(filters, track) is not None


def test_audio_match_identical():
    features = {"energy": 0.8, "danceability": 0.7, "valence": 0.6, "tempo": 120}
    assert audio_match_score(features, features) == 1.0


def test_audio_match_opposite():
    a = {"energy": 1.0}
    b = {"energy": 0.0}
    assert audio_match_score(a, b) == 0.0


def test_audio_match_no_shared_keys():
    assert audio_match_score({"energy": 0.5}, {"tempo": 120}) == 0.5


def test_audio_match_tempo_normalized():
    track = {"tempo": 100}
    ideal = {"tempo": 120}
    score = audio_match_score(track, ideal)
    expected = 1.0 - abs(100 - 120) / 200.0
    assert math.isclose(score, expected, abs_tol=1e-9)


def test_audio_match_tempo_is_normalized():
    score = audio_match_score({"tempo": 60}, {"tempo": 120})
    assert 0.0 <= score <= 1.0
    assert math.isclose(score, 1.0 - 60 / 200.0, abs_tol=1e-9)


def test_audio_match_empty_inputs():
    assert audio_match_score({}, {"energy": 0.5}) == 0.5
    assert audio_match_score({"energy": 0.5}, {}) == 0.5


def test_tag_overlap_empty_ideal_returns_neutral():
    score, matched = tag_overlap_score(["rock"], [])
    assert score == 0.5 and matched == []


def test_tag_overlap_partial_match():
    score, matched = tag_overlap_score(["pop", "dance"], ["pop", "dance", "summer"])
    assert score > 0.5 and "pop" in matched


def test_tag_overlap_full_match_saturates_at_one():
    score, _ = tag_overlap_score(["pop"] * 20, ["pop"])
    assert score == 1.0


def test_tag_overlap_via_alias():
    score, matched = tag_overlap_score(["electronic"], ["edm"])
    assert score > 0.5 and matched == ["electronic"]


def test_build_reason_strong_match():
    assert "Strong" in build_reason(0.7, ["pop"])


def test_build_reason_partial_match():
    assert "Partial" in build_reason(0.5, ["pop"])


def test_build_reason_no_match():
    assert "Doesn't fit" in build_reason(0.2, [])


def test_build_reason_threshold_boundaries():
    assert "Strong" in build_reason(0.65, [])
    assert "Partial" in build_reason(0.45, [])
    assert "Doesn't fit" in build_reason(0.4499, [])


def test_build_reason_just_above_strong_threshold():
    assert "Strong" in build_reason(0.66, [])
    assert "Strong" in build_reason(0.95, [])
    assert "Partial" in build_reason(0.64, [])
    assert "Partial" in build_reason(0.46, [])


def test_build_reason_no_overlap_message_distinct():
    with_tags = build_reason(0.7, ["pop"])
    without_tags = build_reason(0.7, [])
    assert "no tag overlap" in without_tags
    assert "no tag overlap" not in with_tags


def test_build_track_doc_skips_empty_blurb():
    doc_with = build_track_doc("Song", ["X"], ["pop"], [], blurb="A blurb")
    doc_without = build_track_doc("Song", ["X"], ["pop"], [], blurb="")
    assert "A blurb" in doc_with
    assert "A blurb" not in doc_without


def test_audio_match_intersection_is_exactly_shared_keys():
    track = {"energy": 1.0, "tempo": 120}
    ideal = {"energy": 1.0}
    assert audio_match_score(track, ideal) == 1.0


def test_audio_match_partial_set_returns_expected():
    track = {"energy": 0.5, "valence": 0.5, "extra": 999}
    ideal = {"energy": 0.5, "valence": 0.5, "other": 999}
    assert audio_match_score(track, ideal) == 1.0


def test_tag_overlap_denominator_uses_ideal_count():
    score, _ = tag_overlap_score(["pop"], ["pop"] + ["x"] * 9)
    import math as _m

    assert _m.isclose(score, 1 / 3, abs_tol=0.01)


def test_tag_overlap_zero_match_zero_score():
    score, matched = tag_overlap_score(["jazz"], ["pop"])
    assert score == 0.0 and matched == []


def test_build_reason_lists_top_three_matched():
    reason = build_reason(0.8, ["a", "b", "c", "d", "e"])
    assert "a, b, c" in reason and "d" not in reason


def test_tag_matches_alias_works_both_directions():
    assert tag_matches("rap", ["hip hop"])
    assert tag_matches("hip hop", ["rap"])


def test_tag_matches_case_insensitive():
    assert tag_matches("METAL", ["Heavy Metal"])


def test_centroid_of_one_vector():
    assert centroid([[1.0, 2.0, 3.0]]) == [1.0, 2.0, 3.0]


def test_centroid_average():
    result = centroid([[0.0, 2.0], [2.0, 4.0]])
    assert result == [1.0, 3.0]
