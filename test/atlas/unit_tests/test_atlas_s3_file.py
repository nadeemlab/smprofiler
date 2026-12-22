"""Check streaming of atlas files from S3, using a fake client (no network)."""
import io
import tempfile
from pathlib import Path

import numpy as np
from anndata import AnnData
from botocore.exceptions import ReadTimeoutError
from pandas import DataFrame
from scipy.sparse import csr_matrix

from smprofiler.atlas.atlas_file_retrieval import AtlasFileRetrieval
from smprofiler.atlas.s3_file import S3File
from smprofiler.atlas.s3_file import list_s3_files
from smprofiler.atlas.types import CellAtlasSource

GENES = ['A', 'B', 'C', 'D']


class _FakeClient:
    def __init__(self, objects: dict[str, bytes], failures: int = 0):
        self.objects = objects
        self.failures = failures
        self.requests = 0

    def head_object(self, Bucket, Key):
        return {'ContentLength': len(self.objects[Key])}

    def get_object(self, Bucket, Key, Range):
        self.requests += 1
        if self.failures > 0:
            self.failures -= 1
            raise ReadTimeoutError(endpoint_url='s3')
        first, last = map(int, Range.removeprefix('bytes=').split('-'))
        return {'Body': io.BytesIO(self.objects[Key][first:last + 1])}

    def get_paginator(self, _name):
        return self

    def paginate(self, Bucket, Prefix, Delimiter):
        keys = [k for k in self.objects if k.startswith(Prefix) and Delimiter not in k[len(Prefix):]]
        return [{'Contents': [{'Key': k}]} for k in keys] + [{}]


def test_reads_match_ordinary_file():
    data = np.random.default_rng(0).bytes(10_000)
    ordinary = io.BytesIO(data)
    file = S3File(_FakeClient({'k': data}), 's3://bucket/k', block_size=256, max_blocks=3)
    rng = np.random.default_rng(1)
    for _ in range(500):
        offset, size = int(rng.integers(0, 10_100)), int(rng.integers(0, 1_000))
        assert file.seek(offset) == ordinary.seek(offset)
        assert file.read(size) == ordinary.read(size)
        assert file.tell() == ordinary.tell()
    assert file.seek(-5, io.SEEK_END) == 9_995
    assert file.read() == data[-5:]


def test_blocks_are_reused():
    client = _FakeClient({'k': bytes(1000)})
    file = S3File(client, 's3://bucket/k', block_size=1000)
    for offset in range(0, 1000, 10):
        file.seek(offset)
        file.read(10)
    assert client.requests == 1


def test_retries_then_gives_up():
    assert S3File(_FakeClient({'k': b'abc'}, failures=2), 's3://bucket/k').read() == b'abc'
    try:
        S3File(_FakeClient({'k': b'abc'}, failures=100), 's3://bucket/k').read()
    except OSError:
        return
    raise AssertionError('A persistent failure should be raised.')


def test_listing_is_limited_to_the_prefix():
    client = _FakeClient({'atlas/a.h5ad': b'', 'atlas/sub/b.h5ad': b'', 'atlas2/c.h5ad': b''})
    assert list_s3_files(client, 's3://bucket/atlas') == ['s3://bucket/atlas/a.h5ad']
    assert list_s3_files(client, 's3://bucket/atlas/') == ['s3://bucket/atlas/a.h5ad']


def _extract(retrieval: AtlasFileRetrieval) -> np.ndarray:
    return np.concatenate([df.to_numpy() for df in retrieval.form_source_atlas_portions(['C', 'A'])])


def test_same_extraction_from_directory_and_s3():
    # The directory name contains "full", which should only matter in a file name.
    directory = Path(tempfile.mkdtemp()) / 'full_atlas'
    directory.mkdir()
    rng = np.random.default_rng(0)
    matrices = [rng.poisson(0.5, size=(50, 4)).astype(np.float32) for _ in range(3)]
    for name, X in zip(('a', 'b', 'x_full'), (csr_matrix(matrices[0]), matrices[1], matrices[2])):
        AnnData(X, var=DataFrame(index=GENES)).write_h5ad(directory / f'{name}.h5ad')
    expected = np.concatenate(matrices[:2])[:, [2, 0]]

    source = CellAtlasSource.ALLEN_IMMUNE_HEALTH
    assert np.array_equal(_extract(AtlasFileRetrieval(source, str(directory))), expected)

    retrieval = AtlasFileRetrieval(source, str(directory))
    retrieval.atlas_files = 's3://bucket/full_atlas'
    retrieval._s3_client = _FakeClient({f'full_atlas/{p.name}': p.read_bytes() for p in directory.iterdir()})
    assert np.array_equal(_extract(retrieval), expected)


def test_no_files_is_an_error():
    retrieval = AtlasFileRetrieval(CellAtlasSource.ALLEN_IMMUNE_HEALTH, tempfile.mkdtemp())
    try:
        _extract(retrieval)
    except FileNotFoundError:
        return
    raise AssertionError('Missing atlas files should be an error.')


def main():
    test_reads_match_ordinary_file()
    test_blocks_are_reused()
    test_retries_then_gives_up()
    test_listing_is_limited_to_the_prefix()
    test_same_extraction_from_directory_and_s3()
    test_no_files_is_an_error()
    print('atlas S3 streaming: OK')


if __name__ == '__main__':
    main()
