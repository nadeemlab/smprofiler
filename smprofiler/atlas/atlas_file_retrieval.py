import re
from pathlib import Path
from typing import Iterable

import h5py
from anndata.io import read_elem
from anndata.io import sparse_dataset
from pandas import DataFrame
from tqdm import tqdm

from smprofiler.atlas.s3_file import S3File
from smprofiler.atlas.s3_file import create_s3_client
from smprofiler.atlas.s3_file import is_s3_uri
from smprofiler.atlas.s3_file import list_s3_files
from smprofiler.atlas.types import CellAtlasSource
from smprofiler.standalone_utilities.log_formats import colorized_logger

logger = colorized_logger(__name__)


class AtlasFileRetrieval:
    """
    Provides access to reference cell atlas original files, either in a local directory
    or on S3. Files on S3 are streamed, i.e. not saved locally.
    """
    atlas_source: CellAtlasSource
    atlas_files: str

    def __init__(self, atlas_source: CellAtlasSource, atlas_files: str):
        """
        `atlas_files` is a local directory or `s3://bucket/prefix`.
        """
        self.atlas_source = atlas_source
        self.atlas_files = atlas_files
        self._s3_client = create_s3_client() if is_s3_uri(atlas_files) else None

    def form_source_atlas_portions(self, atlas_feature_names: list[str]):
        """
        `yield`s DataFrames of the selected features, one block of cells at a time.
        """
        logger.info('Extracting cell data from ...')
        for file in self._get_atlas_files():
            logger.info(f'   ... {file}')
            for df in self._iterate_feature_subset(file, atlas_feature_names):
                yield df

    def _get_atlas_files(self) -> list[str]:
        if self.atlas_source != CellAtlasSource.ALLEN_IMMUNE_HEALTH:
            raise ValueError(f'Atlas source not supported: {self.atlas_source}')
        files = self._filter_out_full_file(filter(lambda file: file.endswith('.h5ad'), self._list_files()))
        if len(files) == 0:
            raise FileNotFoundError(f'No atlas files (*.h5ad) found in: {self.atlas_files}')
        return files

    def _list_files(self) -> list[str]:
        if self._s3_client is not None:
            return sorted(list_s3_files(self._s3_client, self.atlas_files))
        return sorted(map(str, Path(self.atlas_files).glob('*')))

    def _filter_out_full_file(self, files: Iterable[str]) -> list[str]:
        """
        A guard against accidental usage of the "..._full" source file in
        the case of one specific atlas.
        """
        def _is_full(file: str) -> bool:
            return re.search('full', file.split('/')[-1]) is not None

        files = list(files)
        for file in filter(_is_full, files):
            logger.warning(f'File "{file}" not used, it is missing some features.')
        return [file for file in files if not _is_full(file)]

    def _open(self, file: str) -> h5py.File:
        if self._s3_client is not None:
            return h5py.File(S3File(self._s3_client, file), 'r')
        return h5py.File(file, 'r')

    def _iterate_feature_subset(self, file: str, features: list[str], chunk_size: int = 50000):
        with self._open(file) as f:
            column_indices = read_elem(f['var']).index.get_indexer(features)
            if (column_indices < 0).any():
                raise ValueError(f'Some selected features missing from {file}.')
            X = sparse_dataset(f['X']) if isinstance(f['X'], h5py.Group) else f['X']
            n = X.shape[0]
            for start in tqdm(range(0, n, chunk_size)):
                end = min(start + chunk_size, n)
                block = X[start:end][:, column_indices]
                if hasattr(block, 'toarray'):
                    block = block.toarray()
                yield DataFrame(block, columns=features)
