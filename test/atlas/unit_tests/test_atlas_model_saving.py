"""Check that models are saved one by one during training, using a fake store (no database)."""
from pathlib import Path
from unittest.mock import patch

from psycopg import OperationalError
from psycopg.errors import UndefinedColumn

from smprofiler.atlas.model_saving import ModelSaver
from smprofiler.db.accessors.atlas_models import StoredAtlasModels


class _FakeStore:
    def __init__(self):
        self.saved: list[str] = []
        self.failures: dict[str, Exception] = {}

    def __call__(self, _config_file, records):
        for record in records:
            if record['target_channel'] in self.failures:
                raise self.failures[record['target_channel']]
            self.saved.append(record['target_channel'])


def _record(target: str) -> dict:
    return {'study': 'luad', 'target_channel': target}


def _saver_and_store(enabled: bool = True):
    store = _FakeStore()
    return ModelSaver(Path('config'), enabled), store, patch.object(StoredAtlasModels, 'store_models_in_db', store)


def test_each_model_saved_immediately_and_once():
    saver, store, patched = _saver_and_store()
    with patched:
        saver.save(_record('PD1'))
        assert store.saved == ['PD1']
        saver.save(_record('PDL1'))
        saver.finish()
    assert store.saved == ['PD1', 'PDL1']


def test_retried_after_connection_problem():
    saver, store, patched = _saver_and_store()
    with patched:
        store.failures = {'PD1': OperationalError('connection lost')}
        saver.save(_record('PD1'))
        assert store.saved == []
        store.failures = {}
        saver.save(_record('PDL1'))
        saver.finish()
    assert store.saved == ['PD1', 'PDL1']


def test_one_bad_model_does_not_block_others_and_is_reported():
    saver, store, patched = _saver_and_store()
    with patched:
        store.failures = {'PD1': UndefinedColumn('bad')}
        saver.save(_record('PD1'))
        saver.save(_record('PDL1'))
        assert store.saved == ['PDL1']
        try:
            saver.finish()
        except RuntimeError as error:
            assert 'luad/PD1' in str(error) and 'PDL1' not in str(error)
        else:
            raise AssertionError('finish should raise when a model remains unsaved')


def test_disabled():
    saver, store, patched = _saver_and_store(enabled=False)
    with patched:
        saver.check_ready()
        saver.save(_record('PD1'))
        saver.finish()
    assert store.saved == []


def main():
    test_each_model_saved_immediately_and_once()
    test_retried_after_connection_problem()
    test_one_bad_model_does_not_block_others_and_is_reported()
    test_disabled()
    print('atlas model saving: OK')


if __name__ == '__main__':
    main()
