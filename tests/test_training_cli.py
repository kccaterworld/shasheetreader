"""The training CLI's guard against judging a model on the pieces it learned from."""

import json
from pathlib import Path

import pytest

from shasheetreader.training.cli import _check_not_contaminated

CORPUS = Path(__file__).resolve().parents[1] / "eval/corpus/mutopia"


def _run_dir(tmp_path: Path, piece: str, pdf: Path) -> Path:
    directory = tmp_path / "audiveris" / piece
    directory.mkdir(parents=True)
    (directory / "run.json").write_text(json.dumps({"pdf": str(pdf)}))
    return tmp_path


@pytest.mark.skipif(not (CORPUS / "split.json").exists(), reason="Mutopia corpus not downloaded")
def test_training_on_the_judging_split_is_refused(tmp_path):
    split = json.loads((CORPUS / "split.json").read_text())
    test_piece, dev_piece = str(split["test"][0]), str(split["dev"][0])

    run = _run_dir(tmp_path, "test-piece", CORPUS / test_piece / "score.pdf")
    with pytest.raises(ValueError, match="proves nothing"):
        _check_not_contaminated({"test-piece": Path("x.zip")}, run, "test")

    _run_dir(tmp_path, "dev-piece", CORPUS / dev_piece / "score.pdf")
    _check_not_contaminated({"dev-piece": Path("x.zip")}, run, "test")  # no error
