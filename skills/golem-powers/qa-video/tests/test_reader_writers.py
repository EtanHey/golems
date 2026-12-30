"""Force competing reader-policy writes at the old read/replace boundaries."""
import importlib.util
from pathlib import Path

import pytest


@pytest.fixture
def policy(monkeypatch):
    script = Path(__file__).resolve().parents[1]/'scripts/reader-policy.py'
    spec = importlib.util.spec_from_file_location('policy', script)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    monkeypatch.setattr(module, 'image_dimensions', lambda source: ('png', 1, 1))
    return module


def test_concurrent_additions_keep_both_images(policy, tmp_path, monkeypatch):
    initial, first, second = [tmp_path/name for name in ('initial', 'first', 'second')]
    for image in (initial, first, second):
        image.write_text(image.name)
    admission = policy.admit(tmp_path, [initial], price=.1)
    prepare = policy.prepare_upload
    outcomes = []

    def overlap(source, directory):
        # The outer writer has read the original list but hasn't published yet.
        if source == first:
            try:
                policy.admit(tmp_path, [second], price=.1)
            except ValueError as error:
                assert 'retry' in str(error)
                outcomes.append('retry')
            else:
                outcomes.append('accepted')
        return prepare(source, directory)

    monkeypatch.setattr(policy, 'prepare_upload', overlap)
    policy.admit(tmp_path, [first], price=.1)
    assert len(outcomes) == 1
    policy.validate(admission, [initial, first])
    if outcomes == ['retry']:
        policy.admit(tmp_path, [second], price=.1)
    row = policy.validate(admission, [])
    assert set(row['sheets']) == {str(initial), str(first), str(second)}, 'lost accepted image'
    assert row['estimated_usd'] == .3
    policy.validate(admission, [initial, first, second])
