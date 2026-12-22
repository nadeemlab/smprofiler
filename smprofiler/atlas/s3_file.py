"""
Reading files directly from S3, without saving them to the local filesystem.
"""
import io
import re
from collections import OrderedDict

from boto3 import client as boto3_client
from botocore.config import Config
from botocore.exceptions import BotoCoreError

from smprofiler.standalone_utilities.log_formats import colorized_logger

logger = colorized_logger(__name__)

_BLOCK_SIZE = 16 * 1024 ** 2
_MAX_BLOCKS = 16
_ATTEMPTS = 5


def is_s3_uri(location: str) -> bool:
    return location.startswith('s3://')


def create_s3_client():
    return boto3_client('s3', config=Config(retries={'mode': 'standard', 'max_attempts': _ATTEMPTS}))


def list_s3_files(client, uri: str) -> list[str]:
    """
    URIs of the files directly under the given `s3://bucket/prefix`, like a directory listing.
    """
    bucket, prefix = _parse(uri)
    prefix = prefix.strip('/') + '/' if prefix.strip('/') else ''
    pages = client.get_paginator('list_objects_v2').paginate(Bucket=bucket, Prefix=prefix, Delimiter='/')
    return [f's3://{bucket}/{item["Key"]}' for page in pages for item in page.get('Contents', [])]


def _parse(uri: str) -> tuple[str, str]:
    match = re.match(r'^s3://([^/]+)/?(.*)$', uri)
    if match is None:
        raise ValueError(f'Not a valid S3 URI: {uri}')
    return match.group(1), match.group(2)


class S3File(io.RawIOBase):
    """
    A read-only, seekable file object for one S3 object.

    Data are requested in large blocks, and the most recently used blocks are kept in
    memory. This is because HDF5 does many small reads, while each S3 request is slow
    to start.
    """
    def __init__(self, client, uri: str, block_size: int = _BLOCK_SIZE, max_blocks: int = _MAX_BLOCKS):
        super().__init__()
        self._client = client
        self._bucket, self._key = _parse(uri)
        self._block_size = block_size
        self._max_blocks = max_blocks
        self._blocks: OrderedDict[int, bytes] = OrderedDict()
        self._position = 0
        self._size = client.head_object(Bucket=self._bucket, Key=self._key)['ContentLength']

    def readable(self) -> bool:
        return True

    def seekable(self) -> bool:
        return True

    def tell(self) -> int:
        return self._position

    def seek(self, offset: int, whence: int = io.SEEK_SET) -> int:
        origin = {io.SEEK_SET: 0, io.SEEK_CUR: self._position, io.SEEK_END: self._size}[whence]
        if origin + offset < 0:
            raise ValueError('Negative seek position.')
        self._position = origin + offset
        return self._position

    def readinto(self, buffer) -> int:
        view = memoryview(buffer).cast('B')
        total = max(0, min(len(view), self._size - self._position))
        done = 0
        while done < total:
            index, start = divmod(self._position, self._block_size)
            piece = memoryview(self._get_block(index))[start:start + total - done]
            view[done:done + len(piece)] = piece
            done += len(piece)
            self._position += len(piece)
        return total

    def _get_block(self, index: int) -> bytes:
        if index in self._blocks:
            self._blocks.move_to_end(index)
            return self._blocks[index]
        block = self._fetch_block(index)
        self._blocks[index] = block
        if len(self._blocks) > self._max_blocks:
            self._blocks.popitem(last=False)
        return block

    def _fetch_block(self, index: int) -> bytes:
        """
        The client itself retries failed requests, but not a connection lost during the transfer.
        """
        first = index * self._block_size
        last = min(first + self._block_size, self._size) - 1
        for attempt in range(1, _ATTEMPTS + 1):
            try:
                response = self._client.get_object(Bucket=self._bucket, Key=self._key, Range=f'bytes={first}-{last}')
                block = response['Body'].read()
                if len(block) == last - first + 1:
                    return block
                problem = f'got {len(block)} bytes'
            except BotoCoreError as error:
                problem = str(error)
            logger.warning('Reading s3://%s/%s failed (attempt %d): %s', self._bucket, self._key, attempt, problem)
        raise OSError(f'Could not read bytes {first}-{last} of s3://{self._bucket}/{self._key}')
