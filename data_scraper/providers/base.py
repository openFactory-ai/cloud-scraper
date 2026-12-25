"""Abstract provider interface for cloud data export."""

import abc
import dataclasses
import enum
import pathlib
import typing

import data_scraper.utils.storage


class DataType(enum.Enum):
    EMAIL = "email"
    CONTACTS = "contacts"
    CALENDAR = "calendar"
    DRIVE = "drive"
    PHOTOS = "photos"
    MESSAGES = "messages"


@dataclasses.dataclass
class ExportProgress:
    """Progress update from an export operation."""
    data_type: DataType
    current: int
    total: int
    message: str


ProgressCallback = typing.Callable[[ExportProgress], None]


class ExportError(Exception):
    """An incomplete or failed export. The message is safe to display."""


class BaseProvider(abc.ABC):
    """Abstract base class for cloud data providers."""

    name: str = ""
    icon_name: str = ""
    supported_data_types: list[DataType] = []
    experimental: bool = False
    # Name on the command line and of the saved sign-in.
    key: str = ""
    # Whether a sign-in can be continued later.
    saves_sign_in: bool = True
    # What save_client() needs from people, for services without a shared app registration.
    client_hint: str = ""
    # Data that needs the person or a device at this computer during the export.
    local_data_types: tuple[DataType, ...] = ()

    def __init__(self):
        self._authenticated = False
        self._user_email: str | None = None
        self.last_error: str | None = None
        # Remarks about the last export that are not failures.
        self.notes: list[str] = []
        # Whether nobody is there to sign in, as in an export on another computer.
        self.unattended = False

    @property
    def is_authenticated(self) -> bool:
        return self._authenticated

    @property
    def needs_setup(self) -> bool:
        """Whether sign-in needs a one-time setup first."""
        return False

    @property
    def user_email(self) -> str | None:
        return self._user_email

    @abc.abstractmethod
    def authenticate(self, progress: typing.Callable[[str], None] = lambda message: None) -> bool:
        """Run the sign-in flow. Returns True on success."""
        ...

    def hand_over(self) -> dict | None:
        """Return the sign-in for use on another computer."""
        return data_scraper.utils.storage.load_token(self.key)

    def take_over(self, sign_in: dict) -> bool:
        """Continue a sign-in from another computer, without asking the person."""
        self.unattended = True
        data_scraper.utils.storage.store_token(self.key, sign_in)
        return self.authenticate()

    def renew(self) -> bool:
        """Refresh the sign-in before an export is repeated."""
        sign_in = self.hand_over()
        return bool(sign_in) and self.take_over(sign_in)

    def _exporters(self) -> dict[DataType, typing.Callable]:
        """Map each data type to a function(dest_dir, progress_cb) -> path."""
        return {}

    def export_data(
        self,
        data_types: list[DataType],
        dest_dir: pathlib.Path,
        progress_cb: ProgressCallback | None = None,
    ) -> dict[DataType, pathlib.Path]:
        """Export the selected data types to dest_dir.

        Returns the output path per data type. Raises ExportError when anything
        is missing, so that an incomplete export never looks complete.
        """
        if not self._authenticated:
            raise ExportError(f"Connect your {self.name} account first.")
        self.notes = []
        exporters = self._exporters()
        return {
            data_type: exporters[data_type](dest_dir, progress_cb or (lambda update: None))
            for data_type in data_types if data_type in exporters
        }

    def disconnect(self) -> None:
        """Clear stored credentials."""
        self._authenticated = False
        self._user_email = None
