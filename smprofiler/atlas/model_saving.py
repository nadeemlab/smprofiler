"""
Saving trained models to the database during a training run.
"""
from pathlib import Path

from psycopg import Error as PsycopgError
from psycopg import OperationalError

from smprofiler.db.accessors.atlas_models import StoredAtlasModels
from smprofiler.standalone_utilities.log_formats import colorized_logger

logger = colorized_logger(__name__)


class ModelSaver:
    """
    Saves each model as soon as it is available, so that an interrupted training run
    keeps the models finished up to that point.

    A model that could not be saved is kept in memory, and is tried again when the
    next model is saved and at the end of the run.
    """
    database_config_file: Path
    enabled: bool
    _unsaved: list[dict]

    def __init__(self, database_config_file: Path, enabled: bool):
        self.database_config_file = database_config_file
        self.enabled = enabled
        self._unsaved = []

    def check_ready(self) -> None:
        """
        Raises an exception if the database table is not usable. To be called before training.
        """
        if self.enabled:
            StoredAtlasModels.check_table(self.database_config_file)

    def save(self, model_record: dict) -> None:
        if self.enabled:
            self._unsaved.append(model_record)
            self._save_unsaved()

    def finish(self) -> None:
        """
        Makes a last attempt for any unsaved models. Raises an exception if some remain.
        """
        if not self.enabled:
            logger.info('Not storing models in database.')
            return
        self._save_unsaved()
        if self._unsaved:
            names = ', '.join(f'{r["study"]}/{r["target_channel"]}' for r in self._unsaved)
            raise RuntimeError(f'{len(self._unsaved)} model(s) could not be saved to the database: {names}')

    def _save_unsaved(self) -> None:
        for record in tuple(self._unsaved):
            try:
                StoredAtlasModels.store_models_in_db(self.database_config_file, [record])
            except PsycopgError as error:
                logger.error(
                    'Could not save model %s/%s, will try again later: %s',
                    record['study'], record['target_channel'], error,
                )
                if isinstance(error, OperationalError):
                    break
            else:
                self._unsaved = [r for r in self._unsaved if r is not record]
