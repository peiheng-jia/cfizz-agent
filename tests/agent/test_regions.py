import pytest

from cfizz.agent.regions import compartment_blocks, region_spec


def test_sign_switches_and_selection(tmp_path):
    def track(name, values):
        path = tmp_path / name
        path.write_text("chrom\tstart\tend\tE1\n" + "".join(
            f"chr1\t{i * 100}\t{i * 100 + 100}\t{value}\n"
            for i, value in enumerate(values)
        ))
        return path

    a = track("a", [1, 1, 0, 1, -1, -1, -1, 1])
    b = track("b", [-1, -1, -1, -1, 1, "NA", 1, 1])
    blocks = compartment_blocks(a, b, 100, {"chr1": 800})
    assert [row["id"] for row in blocks] == [
        "chr1:0-200:A_to_B", "chr1:300-400:A_to_B",
        "chr1:400-500:B_to_A", "chr1:600-700:B_to_A",
    ]
    assert blocks[0]["bins"] == 2
    assert compartment_blocks(b, a, 100, {"chr1": 800})[0]["kind"] == "B_to_A"
    base = dict(export={}, viewport={}, metadata={}, data_sources=[dict(sample="b"), dict(sample="a")])
    spec = region_spec(base, blocks[0], "a", "b", "selected")
    assert spec["data_sources"][0]["sample"] == "a"
    assert spec["viewport"]["start"] == 0 and spec["viewport"]["end"] == 800
    assert spec["metadata"]["comparison"]["event"] == blocks[0]
    assert base["viewport"] == {}
    a.write_text(a.read_text() + "chr1\t0\t100\t1\n")
    with pytest.raises(ValueError, match="Duplicate"):
        compartment_blocks(a, b, 100, {"chr1": 800})


def test_exact_loop_comparison_reverses_and_deduplicates(tmp_path):
    from cfizz.agent.regions import loop_events, event_render_args

    a, b = tmp_path / "a", tmp_path / "b"
    a.write_text("chr1\t10\t20\tchr1\t40\t50\n" * 2 + "chr1\t0\t10\tchr2\t100\t110\n")
    b.write_text("chrom1\tstart1\tend1\tchrom2\tstart2\tend2\n"
                 "chr1\t40\t50\tchr1\t10\t20\nchr1\t10\t20\tchr1\t70\t80\n")
    events = loop_events(a, b, 10, {"chr1": 100})
    assert len(events) == 1 and events[0]["kind"] == "gain"
    assert loop_events(b, a, 10, {"chr1": 100})[0]["kind"] == "lost"
    spec = region_spec(dict(figure_type="loop_diff_region", export={}, viewport={}, metadata={},
                            data_sources=[]), events[0], "A", "B", "test")
    args = event_render_args(spec, dict(start=0, end=100, sample_names=["B", "A"]), tmp_path)
    assert args["sample_names"] == ["B (gain)", "A"]
    assert args["loops_paths"][1] is None
    assert (tmp_path / "event.bedpe").read_text() == "chr1\t10\t20\tchr1\t70\t80\n"


def test_boundary_matching_and_window_validation(tmp_path):
    from cfizz.agent.regions import boundary_events

    a, b = (tmp_path / f"{name}.100kb.boundaries.tsv" for name in "ab")
    a.write_text("chrom\tstart\tend\nchr1\t0\t10000\nchr1\t100000\t110000\nchr1\t200000\t210000\n")
    b.write_text("chr1\t0\t10000\nchr1\t120000\t130000\nchr1\t300000\t310000\n")
    events = boundary_events(a, b, 10000, {"chr1": 400000})
    assert [e["kind"] for e in events] == ["shift", "lost", "gain"]
    assert events[0]["window"] == 100000
    assert events[0]["control_start"] == 100000
    assert events[0]["treatment_start"] == 120000
    other = b.rename(tmp_path / "b.500kb.boundaries.tsv")
    with pytest.raises(ValueError, match="same boundary window"):
        boundary_events(a, other, 10000, {"chr1": 400000})
