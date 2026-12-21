"""The service's edge: what argv and the six config layers said, validated into one record.

The record the rest of the program reads is a frozen dataclass with no framework in it
(``application/options.py``). Getting there from a command line and a stack of files is a parsing
job - a window written ``"0.6"`` in a file is 0.6, a console list arrives as JSON from an
environment variable - so the parsing happens HERE, in a pydantic model that keeps the archive's
fields, coercions and validators exactly.

Keeping the VALIDATORS, and not only the field types, is what makes the refusals identical rather
than similar. A validator that raises something other than a ``ValueError`` aborts a pydantic run
instead of being collected into it, so a bad device id beside a missing address refuses the device
id and never mentions the address. That is what the archive did, and the golden options corpus
records it case by case.

Two checks that look like invariants are here rather than on the record, because they are
questions about the MACHINE rather than about the option set: whether the database's directory
exists, and - for the other program - whether an address is one this house never touches.
"""

import dataclasses
from pathlib import Path
from typing import TYPE_CHECKING, Any, cast

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    SecretStr,
    TypeAdapter,
    ValidationError,
    field_validator,
    model_validator,
)

from ...__init__conf__ import service_command
from ...application.options import (
    DEFAULT_BASE_URL,
    IDLE_OFF_MIN,
    LIBRARY_ASK_AGAIN_S,
    LIBRARY_COUNTRY_FLOOR,
    LIBRARY_DOWNLOAD_DEADLINE_S,
    LIBRARY_FALLBACK_TRIES,
    LIBRARY_LATEST_DEADLINE_S,
    LIBRARY_MAX_ARCHIVE_MB,
    LIBRARY_NO_AUDIO_S,
    LIBRARY_REPO,
    LIBRARY_SETTLE_S,
    LIBRARY_WORLD_FLOOR,
    MPD_HOST,
    MPD_PORT,
    MPD_REWIND_S,
    REGISTRY_POLL_S,
    WEB_PORT,
    ChannelPolicy,
    ServiceOptions,
    allowed_subnets_or_refuse,
    default_device_id,
    host_names_or_refuse,
    house_countries_or_refuse,
    shelf_order_or_refuse,
)
from ...application.outcome import ExitCode, OptionsError, device_id_or_refuse, preference_or_refuse, tcp_port_or_refuse
from ...domain.database_url import carries_a_password
from ...domain.dialling import WINDOW_DEFAULT_S
from ...domain.housevolume import PAGE_STEP
from ...domain.longpress import HOLD_THRESHOLD_DEFAULT_S
from ...domain.membership import UNREACHABLE_TIMEOUT_S
from ...domain.preferences import FADE_DEFAULT_S, HousePreferences, PreferenceName
from ...domain.secret import Secret
from ...domain.switch import POLL_S
from ..config.loader import ENV_PREFIX
from ..config.settings_map import config_path_of, env_name_of, service_settings, unknown_settings
from ..logging.narration import log

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence

    from lib_layered_config import Config

    from ...domain.library import ShelfOrder
    from ...domain.logfn import LogFn

__all__ = [
    "ChannelPolicyInput",
    "GivenAsNull",
    "ServiceOptionsInput",
    "configured_database_text",
    "configured_settings",
    "database_password_of",
    "database_setting_of",
    "database_text_or_refuse",
    "device_id_given_as_null",
    "given_as_null",
    "layered_preferences",
    "layered_shelf_order",
    "merge_service_settings",
    "no_value_anywhere",
    "parse_service_options",
    "scoped_to_the_configured_database",
]

_PREFERENCE_FIELDS = ("dial_window_s", "hold_threshold_s", "mpd_rewind_s", "fade_s", "consoles_allowed", "idle_off_min")
"""The record fields that are preferences; each one's config path IS its preference name."""

_SHELF_ORDER_FIELDS = ("library_house_countries", "library_world_floor", "library_country_floor")
"""The record fields ``library show`` reads to order a shelf as the service does."""

_DATABASE_FIELD = "database"
"""The record field the database setting fills. Its dotted config path comes from the settings
map (:func:`config_path_of`), so no message here spells ``database.url`` itself."""

_DEVICE_ID_FIELD = "device_id"
"""The one required field that has a fallback: given nowhere, it is this host's MAC."""

_CREDENTIAL_FIELD = "database_password"
"""The record field the password setting fills; its config path likewise comes from the map.
Named for what it holds rather than with the word itself, which a secret scanner reads as a
password literal assigned in code."""


class ChannelPolicyInput(BaseModel):
    """A channel policy as a config file delivers it, before it is the record's own.

    Its own model rather than a nested dict, so that a port written ``"x"`` is refused as
    ``channel_policy.port`` and not as the whole table.
    """

    model_config = ConfigDict(frozen=True)

    port: int = ChannelPolicy().port
    backoff_s: tuple[float, ...] = ChannelPolicy().backoff_s

    def record(self) -> ChannelPolicy:
        """The validated policy as the frozen record the program reads."""
        return ChannelPolicy(port=self.port, backoff_s=self.backoff_s)


class ServiceOptionsInput(BaseModel):
    """One service as argv and the config layers delivered it, before it is the record.

    The archive's ``ServiceOptions`` model, field for field and validator for validator. What moved
    is where it sits: the record it produces is a frozen dataclass now, and this is the boundary that
    produces it.
    """

    # lib_layered_config reads an unquoted all-digit value (a device id with no letter in it, a host
    # label) as an int; the conversion is lossless, so turning it back into text restores what the
    # operator wrote. The database and password fields refuse a number in their own validators,
    # which run before this coercion and stay as they were.
    model_config = ConfigDict(frozen=True, coerce_numbers_to_str=True)

    bind_ip: str
    device_id: str
    database: str
    """The house database: a URL, or a plain path meaning a SQLite file (``adapters/files/house_db.py``)."""
    database_password: SecretStr | None = None
    """The PostgreSQL password. pydantic's ``SecretStr`` while it is parsed here, so a validation
    error or a repr of this model cannot show it; the record receives the domain's ``Secret``."""
    # A number is never a registry URL, and the golden corpus pins that refusal, so the model-wide
    # coercion is switched off for this one field.
    registry_url: str = Field(default=DEFAULT_BASE_URL, coerce_numbers_to_str=False)
    consoles_allowed: tuple[str, ...] = ()
    """Device ids of consoles that may be taken into the zone anyway.

    A Lifestyle console is otherwise left out and not even watched: an API POWER flips its input,
    so a service that reached it would change what somebody is doing in the room it stands in.
    """
    dial_window_s: float = WINDOW_DEFAULT_S
    """How long a speaker's digits are collected into one number before it is read.

    ONE setting for the house, not one per speaker: the design considered per-speaker and declined
    it. The bounds are measured (``domain/dialling.py``). A calibration at a speaker measures it on
    the person who presses, and what it measured outranks this value (``domain/calibration.py``).
    """
    hold_threshold_s: float = HOLD_THRESHOLD_DEFAULT_S
    """How long a key must stay down to be held rather than tapped."""
    registry_poll_s: float = REGISTRY_POLL_S
    switch_poll_s: float = POLL_S
    unreachable_timeout_s: float = UNREACHABLE_TIMEOUT_S
    idle_off_min: float = IDLE_OFF_MIN
    """Minutes paused, or an own channel at its end, before every speaker in multiroom is switched off."""
    channel_policy: ChannelPolicyInput = ChannelPolicyInput()
    """Where a speaker's notification channel is and how patiently a lost one is retried."""
    mpd_host: str = MPD_HOST
    """Where MPD answers, for the channels whose sound is a stored playlist it holds."""
    mpd_port: int = MPD_PORT
    mpd_rewind_s: float = MPD_REWIND_S
    """How far back an MPD channel starts when the house comes back to it."""
    fade_s: float = FADE_DEFAULT_S
    """How long a joining box's volume climbs back."""
    # The library's settings carry no validators here: their bounds are the record's own
    # (``ServiceOptions.__post_init__``), which this boundary builds last, so one rule decides them.
    library_repo: str = Field(default=LIBRARY_REPO, coerce_numbers_to_str=False)
    library_update_minute: int | None = None
    library_max_archive_mb: int = LIBRARY_MAX_ARCHIVE_MB
    library_house_countries: tuple[str, ...] = ()
    library_world_floor: int = LIBRARY_WORLD_FLOOR
    library_country_floor: int = LIBRARY_COUNTRY_FLOOR
    library_latest_deadline_s: float = LIBRARY_LATEST_DEADLINE_S
    library_download_deadline_s: float = LIBRARY_DOWNLOAD_DEADLINE_S
    library_settle_s: float = LIBRARY_SETTLE_S
    library_no_audio_s: float = LIBRARY_NO_AUDIO_S
    library_fallback_tries: int = LIBRARY_FALLBACK_TRIES
    library_ask_again_s: float = LIBRARY_ASK_AGAIN_S
    # The web settings carry no bound here either: ServiceOptions.__post_init__ decides them.
    web_bind_ip: str = ""
    web_port: int = WEB_PORT
    web_allowed_subnets: tuple[str, ...] = ()
    web_host_names: tuple[str, ...] = ()
    web_volume_step: int = PAGE_STEP

    @field_validator("web_allowed_subnets", mode="before")
    @classmethod
    def _subnets_never_bare_text(cls, value: object) -> object:
        """A bare string is the record's refusal by name, not pydantic's "a valid tuple"."""
        if isinstance(value, str):
            allowed_subnets_or_refuse(value)
        return value

    @field_validator("web_host_names", mode="before")
    @classmethod
    def _host_names_never_bare_text(cls, value: object) -> object:
        """A bare string is the record's refusal by name, as for the subnets."""
        if isinstance(value, str):
            host_names_or_refuse(value)
        return value

    @field_validator("device_id")
    @classmethod
    def _twelve_hex_digits(cls, value: str) -> str:
        return device_id_or_refuse(value)

    @field_validator(_DATABASE_FIELD, mode="before")
    @classmethod
    def _database_as_text(cls, value: object) -> str | None:
        return database_text_or_refuse(value)

    @field_validator("library_house_countries", mode="before")
    @classmethod
    def _house_countries_never_bare_text(cls, value: object) -> object:
        """A bare string is the record's refusal by name, not pydantic's "a valid tuple".

        ``library show`` hands the same value to the same rule without this model, so both commands
        refuse one configuration in the same words.
        """
        if isinstance(value, str):
            house_countries_or_refuse(value)
        return value

    @field_validator(_DATABASE_FIELD)
    @classmethod
    def _no_password_in_a_database_url(cls, value: str) -> str:
        """A URL is echoed by envelopes, `config` and logs; the password is the ``database.password``
        setting instead (or libpq's own ``~/.pgpass``). The store refuses it too, for the verbs that
        reach it without this record.

        The rule - which shapes carry a password, and how to tell - lives in
        ``domain/database_url.py`` rather than here, so this layer (which may not import
        ``adapters/files`` and so cannot share SQLAlchemy's own parser) and the store agree on it
        without keeping two copies of it. That rule reads the text no more loosely than
        SQLAlchemy does, which is what lets this layer refuse without the parser.
        """
        if carries_a_password(value):
            message = (
                "refused: the database URL carries a password; "
                f"give it as {config_path_of(_CREDENTIAL_FIELD)} (or keep it in ~/.pgpass) instead"
            )
            raise OptionsError(message, exit_code=ExitCode.REFUSED)
        return value

    @field_validator(_CREDENTIAL_FIELD, mode="before")
    @classmethod
    def _password_as_text(cls, value: object) -> str | None:
        """The text ``SecretStr`` accepts. From the command line the value has already passed
        :func:`configured_settings`; this keeps the same refusal, in the same words, for a caller
        that hands :func:`parse_service_options` a mapping of its own, which pydantic would
        otherwise refuse by the record field's name in its own words."""
        return password_text_or_refuse(value)

    @field_validator("dial_window_s")
    @classmethod
    def _inside_the_measured_bounds(cls, value: float) -> float:
        """Below the floor a two-digit number starts splitting into two; above the ceiling the
        wait stops reading as a wait and starts reading as a fault."""
        return preference_or_refuse(PreferenceName.WINDOW, value)

    @field_validator("mpd_port")
    @classmethod
    def _a_port_a_caller_can_dial(cls, value: int) -> int:
        """Zero means "any free port" to a listener and nothing at all to a caller."""
        return tcp_port_or_refuse(value, what="the mpd port")

    @field_validator("mpd_rewind_s")
    @classmethod
    def _an_overlap_rather_than_a_jump_forward(cls, value: float) -> float:
        """A negative overlap would start LATER than the house stopped, skipping what it did not
        hear, which is the one thing this setting must not be able to do. Zero is allowed and
        means no overlap at all, which is what music rather than speech wants."""
        return preference_or_refuse(PreferenceName.REWIND, value)

    @field_validator("hold_threshold_s")
    @classmethod
    def _a_hold_a_person_can_make(cls, value: float) -> float:
        """Below the floor an ordinary slow tap is read as a hold; above the ceiling a held key
        acts so late that the person has let go and pressed again."""
        return preference_or_refuse(PreferenceName.HOLD, value)

    @field_validator("fade_s")
    @classmethod
    def _a_fade_a_room_does_not_wait_out(cls, value: float) -> float:
        """Above the ceiling a joining room is quiet long enough to read as a fault."""
        return preference_or_refuse(PreferenceName.FADE, value)

    @field_validator("consoles_allowed")
    @classmethod
    def _consoles_named_by_device_id(cls, value: tuple[str, ...]) -> tuple[str, ...]:
        """A typo here would allow nothing and say nothing, or allow a box nobody meant."""
        return preference_or_refuse(PreferenceName.CONSOLES, value)

    @field_validator("idle_off_min")
    @classmethod
    def _an_idle_time_or_never(cls, value: float) -> float:
        """Zero is never; below it there is no time to wait."""
        return preference_or_refuse(PreferenceName.IDLE, value)

    @model_validator(mode="after")
    def _somewhere_for_the_database(self) -> ServiceOptionsInput:
        """Refused now rather than hours later, when the first speaker joins and nothing can save."""
        path = _database_file(self.database)
        if path is not None and not path.parent.is_dir():
            message = f"refused: {path.parent} is not a directory to keep the house database in"
            raise OptionsError(message, exit_code=ExitCode.REFUSED)
        return self

    def record(self) -> ServiceOptions:
        """The validated settings as the frozen record the service runs on.

        Every check above has already passed, so the record's own ``__post_init__`` - which
        repeats the device id and the window for a caller that builds one directly - cannot
        refuse what reaches it here.
        """
        return ServiceOptions(
            bind_ip=self.bind_ip,
            device_id=self.device_id,
            database=self.database,
            database_password=_secret_of(self.database_password),
            registry_url=self.registry_url,
            consoles_allowed=self.consoles_allowed,
            dial_window_s=self.dial_window_s,
            hold_threshold_s=self.hold_threshold_s,
            registry_poll_s=self.registry_poll_s,
            switch_poll_s=self.switch_poll_s,
            unreachable_timeout_s=self.unreachable_timeout_s,
            idle_off_min=self.idle_off_min,
            channel_policy=self.channel_policy.record(),
            mpd_host=self.mpd_host,
            mpd_port=self.mpd_port,
            mpd_rewind_s=self.mpd_rewind_s,
            fade_s=self.fade_s,
            library_repo=self.library_repo,
            library_update_minute=self.library_update_minute,
            library_max_archive_mb=self.library_max_archive_mb,
            library_house_countries=self.library_house_countries,
            library_world_floor=self.library_world_floor,
            library_country_floor=self.library_country_floor,
            library_latest_deadline_s=self.library_latest_deadline_s,
            library_download_deadline_s=self.library_download_deadline_s,
            library_settle_s=self.library_settle_s,
            library_no_audio_s=self.library_no_audio_s,
            library_fallback_tries=self.library_fallback_tries,
            library_ask_again_s=self.library_ask_again_s,
            web_bind_ip=self.web_bind_ip,
            web_port=self.web_port,
            web_allowed_subnets=self.web_allowed_subnets,
            web_host_names=self.web_host_names,
            web_volume_step=self.web_volume_step,
        )


_REQUIRED_FIELDS = tuple(name for name, field in ServiceOptionsInput.model_fields.items() if field.is_required())
"""The fields with no pydantic default: ``bind_ip``, ``device_id`` and ``database`` today. A higher
layer's explicit ``null`` over ``bind_ip`` or ``database`` is refused by the place it was written
(:class:`GivenAsNull`, :func:`given_as_null`) rather than as a record field that is not a string.
``device_id`` is refused by a sentence of its own (:func:`device_id_given_as_null`), because given
nowhere it falls back to this host's MAC and "give it somewhere" would be false. A field WITH a
default is left alone, because ``None`` there is a value that field's own default or a later layer
is entitled to fill, not a refusal this program should manufacture."""

_NULL_IS_REFUSED_BY_ITS_PLACE = tuple(name for name in _REQUIRED_FIELDS if name != _DEVICE_ID_FIELD)
"""The required fields whose ``null`` :func:`configured_settings` replaces with a :class:`GivenAsNull`."""


@dataclasses.dataclass(frozen=True)
class GivenAsNull:
    """A required setting a config layer wrote as ``null``, kept with the place it was written.

    It stands in the configured mapping where the ``None`` was, so a typed option still replaces it
    in the merge exactly as it replaces any configured value, and only a null the run would actually
    use is refused. Dropping the ``None`` instead, as this once did, refused it as a value given
    nowhere - false whenever a lower layer holds a real value the null hides, and it sent the reader
    to add what is already there.
    """

    where: str
    """The place, as a refusal names it: an environment variable, ``--set``, or a ``.env`` file."""


def given_as_null(field_name: str, null: GivenAsNull) -> OptionsError:
    """The refusal (exit 2) for a required setting a layer wrote as ``null``, naming where it was written.

    Removing the null is the first way out because it is the one that leaves everything else as it
    was: whatever a lower layer says then applies, and a lower layer saying nothing brings back the
    refusal for a value given nowhere, which names every place a value can go.
    """
    path = config_path_of(field_name)
    flag = f"--{field_name.replace('_', '-')}"
    message = (
        f"refused: {path} is null in {null.where}; an explicit null is not a value. "
        f"Remove it there so a lower layer's value applies, or give one on the command line ({flag})."
    )
    return OptionsError(message, exit_code=ExitCode.ERROR)


def _written_in(field_name: str, origin: Mapping[str, Any] | None) -> str:
    """Where a layer wrote a setting, in the words a refusal uses. A TOML file cannot write a null,
    so the three layers that can are named precisely and anything else by its layer and path."""
    layer = None if origin is None else origin.get("layer")
    path = None if origin is None else origin.get("path")
    if layer == "env":
        return f"the environment ({ENV_PREFIX}{env_name_of(field_name)})"
    if layer == "override":
        return f"--set {config_path_of(field_name)}"
    if layer == "dotenv":
        return f"the .env file {path}"
    return f"the {layer} layer ({path})" if path else f"the {layer or 'unknown'} layer"


def database_text_or_refuse(value: object) -> str | None:
    """A database setting as text, ``None`` passed through. Raises :class:`OptionsError` (exit 2).

    The environment layer reads a value opening with ``[`` or ``{`` as JSON and digits as a
    number, and ``--set`` reads JSON too, so ``database.url`` can arrive as a list, a table or a
    number. None of them is a URL or a path, and turning one back into text would name a file
    nobody meant (a number) or hand the store the printed form of a list, password and all. It is
    refused instead, naming the setting and the type it arrived as, never the value. ``None`` is
    passed through, because no value is not a type error but no database: the store verbs answer it
    with :func:`no_value_anywhere` (:func:`database_setting_of`). A ``null`` a layer wrote never
    reaches here: :func:`configured_settings` has replaced it with a :class:`GivenAsNull`, which each
    caller answers itself.
    """
    if value is None or isinstance(value, str):
        return value
    message = (
        f"refused: {config_path_of(_DATABASE_FIELD)} arrived as {type(value).__name__}, not as text; "
        "quote it, in a config file or in --set"
    )
    raise OptionsError(message, exit_code=ExitCode.ERROR)


def password_text_or_refuse(value: object) -> str | None:
    """A password setting as text, ``None`` when there is none. Raises :class:`OptionsError` (exit 2).

    Empty is none: the store then hands the driver no password, and libpq's own ``~/.pgpass``,
    ``PGPASSFILE`` and ``PGPASSWORD`` apply. A value that is not text is refused rather than turned
    back into text: the environment layer reads ``8675309`` as a number and ``true`` as a
    boolean, so converting it would hand the driver a password that differs from the one written.
    The refusal names the setting and the type it arrived as, never the value. It exits 2, like
    the password that arrived as no value: a password setting that cannot be used means the
    program could not run, not that it ran and the answer was no.
    """
    if value is None or value == "":
        return None
    if isinstance(value, SecretStr):
        return value.get_secret_value() or None
    if isinstance(value, str):
        return value
    message = (
        f"refused: {config_path_of(_CREDENTIAL_FIELD)} arrived as {type(value).__name__}, not as text; "
        "quote it, in a config file or in --set"
    )
    raise OptionsError(message, exit_code=ExitCode.ERROR)


def _refuse_a_malformed_password(configured: Mapping[str, Any]) -> None:
    """Refuse (exit 2) a password setting that is present but is not a password: no value, or not text.

    ``--set database.password=null`` (``none`` too, in any case) and a ``null`` in a JSON or YAML
    file in a ``config.d`` directory are no value. Passed on, that would mean "no password" while
    somebody plainly wrote one, and ``config`` would still list the setting as written there. The
    environment and a ``.env`` never produce it for this setting: they keep ``null`` and ``none``
    as text for a sensitive key, so a password spelled that way there is that password.
    A setting that is absent, or empty text, stays "no password": only the mapping can tell
    absent from present-but-nothing, which is why this reads the mapping rather than the value.
    Anything else that is not text is refused by :func:`password_text_or_refuse`, the one rule for
    what a usable password is. Both refusals name the setting, never what was written.

    This runs on the configuration as it was read, before any typed ``--database`` decides whether
    the password is used (:func:`scoped_to_the_configured_database`), so a malformed password is
    refused whatever database the command opens.
    """
    if _CREDENTIAL_FIELD not in configured:
        return
    if configured[_CREDENTIAL_FIELD] is None:
        message = (
            f"refused: {config_path_of(_CREDENTIAL_FIELD)} arrived as no value, which is not the same as no password; "
            "leave the setting out (or drop the --set) for no password, or write the password as text"
        )
        raise OptionsError(message, exit_code=ExitCode.ERROR)
    password_text_or_refuse(configured[_CREDENTIAL_FIELD])


def _secret_of(value: SecretStr | None) -> Secret | None:
    """The parsed password as the domain's secret; an empty one is none."""
    if value is None:
        return None
    text = value.get_secret_value()
    return Secret(text) if text else None


def scoped_to_the_configured_database(
    configured: Mapping[str, Any], *, typed: str | None, narrate: LogFn = log
) -> dict[str, Any]:
    """The settings, less the configured password when a typed database is not the configured one.

    The password in the configuration belongs to the database in the configuration. It goes along
    when nothing was typed, or when what was typed is exactly the configured ``database.url``; for
    any other typed database it is left out, so a SQLite file typed for one command is not refused
    for having been handed a password, and a URL naming another server is not sent this one's.
    libpq's own ``~/.pgpass``, ``PGPASSFILE`` and ``PGPASSWORD`` still apply to it. One line says
    so, naming the setting and neither the password nor the typed database.

    Only a well-formed password is ever left out here. One that arrived as no value or as anything
    but text is refused before this runs (:func:`configured_settings`), so it refuses even beside a
    typed database that would not use it.

    The service run and the store verbs both call this, so the two cannot come to disagree about
    which database a configured password is for. ``narrate`` is where that line goes: ``config``
    passes one that says nothing, because it prints every setting already and its STDOUT is the view.
    """
    scoped = dict(configured)
    if typed is None or typed == configured.get(_DATABASE_FIELD) or scoped.get(_CREDENTIAL_FIELD) in (None, ""):
        return scoped
    del scoped[_CREDENTIAL_FIELD]
    narrate(
        "config",
        f"the configured {config_path_of(_CREDENTIAL_FIELD)} was not used: the typed --database is not the "
        f"configured {config_path_of(_DATABASE_FIELD)}",
    )
    return scoped


def database_password_of(configured: Mapping[str, Any]) -> Secret | None:
    """The password the configuration layers give, for the store verbs that open the database
    without building the whole option record: text as the secret, empty as none. The same rule as
    the record's own field; on the mapping :func:`configured_settings` returns it can no longer
    refuse, because that has already refused a password that is not text."""
    text = password_text_or_refuse(configured.get(_CREDENTIAL_FIELD))
    return Secret(text) if text else None


def database_setting_of(configured: Mapping[str, Any]) -> str:
    """The database the configuration layers give, for the store verbs that open it without
    building the whole option record: text, or refused (exit 2) as not text or as given nowhere,
    by the same two rules the record's own field follows, or as a null by where it was written."""
    null = configured.get(_DATABASE_FIELD)
    if isinstance(null, GivenAsNull):
        raise given_as_null(_DATABASE_FIELD, null)
    setting = configured_database_text(configured)
    if setting is None:
        raise no_value_anywhere([_DATABASE_FIELD])
    return setting


def configured_database_text(configured: Mapping[str, Any]) -> str | None:
    """The database the configuration layers give, as text, or ``None`` when no layer gives one.
    Refused (exit 2) only when it arrived as something that is not text. A null a layer wrote is no
    database here: this answers a reader (``config``), and a reader shows the null rather than refuse it."""
    value = configured.get(_DATABASE_FIELD)
    if isinstance(value, GivenAsNull):
        return None
    return database_text_or_refuse(value)


def _database_file(database: str) -> Path | None:
    """The file a database setting names when it is a plain path; a URL is checked by the store at open."""
    return None if "://" in database else Path(database)


def merge_service_settings(*, configured: Mapping[str, Any], given: Mapping[str, Any]) -> dict[str, Any]:
    """The configuration layers first, then whatever was actually typed on top.

    A CLI value counts as typed when it is neither ``None`` nor an empty tuple: a repeatable option
    nobody used arrives as ``()``, and letting that overwrite a configured list would mean the
    command line could only ever add consoles and never leave the configured ones alone.
    """
    merged: dict[str, Any] = dict(configured)
    merged.update({key: value for key, value in given.items() if value is not None and value != ()})
    merged.setdefault("device_id", default_device_id())
    return merged


def parse_service_options(  # noqa: PLR0913 - one keyword per field; collapsing them is the untyped dict this avoids
    *,
    bind_ip: str | None,
    device_id: str | None,
    database: str | None,
    registry_url: str | None,
    allow_console: Sequence[str],
    unreachable_timeout_s: float | None,
    dial_window_s: float | None,
    mpd_host: str | None,
    mpd_port: int | None,
    mpd_rewind_s: float | None,
    configured: Mapping[str, Any],
) -> ServiceOptions:
    """Validate what the CLI and the config files between them said.

    Raises :class:`OptionsError` on a refusal, including the one refusal click used to make
    itself: a setting that has no default and was given nowhere.
    """
    given = {
        "bind_ip": bind_ip,
        "device_id": device_id,
        "database": database,
        "consoles_allowed": tuple(allow_console),
        "registry_url": registry_url,
        "unreachable_timeout_s": unreachable_timeout_s,
        "dial_window_s": dial_window_s,
        "mpd_host": mpd_host,
        "mpd_port": mpd_port,
        "mpd_rewind_s": mpd_rewind_s,
    }
    merged = merge_service_settings(
        configured=scoped_to_the_configured_database(configured, typed=database), given=given
    )
    # The environment layer and `--set` read `null` and `none` as no value (text, for a secret). Left as
    # it arrived, pydantic would refuse a required field as not a string, naming the record field
    # rather than the setting. A null the layers wrote arrives here as a GivenAsNull and is refused
    # by where it was written; a bare None (a mapping not read through configured_settings) is
    # dropped, so it is a value given nowhere. Only a REQUIRED field is touched: one with a default
    # is correctly a value of None if a later layer (or the default itself) does not fill it, which
    # is not this program's business to second-guess.
    if _DEVICE_ID_FIELD in merged and merged[_DEVICE_ID_FIELD] is None:
        raise device_id_given_as_null()
    for name in _REQUIRED_FIELDS:
        value = merged.get(name)
        if isinstance(value, GivenAsNull):
            raise given_as_null(name, value)
        if name in merged and value is None:
            del merged[name]
    try:
        return ServiceOptionsInput.model_validate(merged).record()
    except ValidationError as exc:
        raise _refusal(exc) from exc


def _refusal(exc: ValidationError) -> OptionsError:
    """A pydantic complaint turned into the sentence an operator can act on; a missing setting is
    :func:`no_value_anywhere`'s."""
    missing = sorted({str(error["loc"][0]) for error in exc.errors() if error["type"] == "missing" and error["loc"]})
    if missing:
        return no_value_anywhere(missing)
    complaints = "; ".join(f"{'.'.join(str(part) for part in error['loc'])}: {error['msg']}" for error in exc.errors())
    return OptionsError(f"refused: {complaints}", exit_code=ExitCode.ERROR)


def no_value_anywhere(missing: Sequence[str]) -> OptionsError:
    """The refusal (exit 2) for settings that have no default and were given nowhere.

    Named with the places each can be put, because the whole point of the configuration layers is
    that the command line is no longer the only one, and an error that only mentions the flag would
    send a reader back to the unit file. The run and the store verbs both refuse a missing database
    with this, so the two say it in the same words.
    """
    names = ", ".join(missing)
    flags = " ".join(f"--{name.replace('_', '-')}" for name in missing)
    where = ", ".join(sorted(config_path_of(name) for name in missing))
    message = (
        f"refused: no value anywhere for {names}. "
        f"Give it on the command line ({flags}), or in a config file as {where} - "
        f"run `{service_command} config-deploy --target user` to write one - "
        f"or set {ENV_PREFIX}{env_name_of(missing[0])}."
    )
    return OptionsError(message, exit_code=ExitCode.ERROR)


def device_id_given_as_null() -> OptionsError:
    """The refusal (exit 2) for a device id a config layer, the environment or ``--set`` gave as null.

    Not :func:`no_value_anywhere`: a device id given nowhere is no refusal at all, because the
    service then takes this host's MAC, so telling the reader to give one would send them to fix
    something that was never broken. The null itself is still refused rather than read as "use the
    MAC", because it is somebody writing a value this program cannot read as an id, and a guess about
    what they meant would name the zone after a machine they may not have chosen.
    """
    message = (
        f"refused: {config_path_of(_DEVICE_ID_FIELD)} is null (in a config file, --set, or "
        f"{ENV_PREFIX}{env_name_of(_DEVICE_ID_FIELD)}); an explicit null is not a device id. "
        "Remove it to fall back to this host's MAC address, or give an id (--device-id)."
    )
    return OptionsError(message, exit_code=ExitCode.ERROR)


def configured_settings(config: Config, *, narrate: LogFn = log) -> dict[str, Any]:
    """What the config files said, with a line for anything in our sections that is not a setting.

    The record ignores an unknown key either way, which is the right behaviour for a house - a
    stray key must not stop the speakers working - but a misspelled setting that does nothing and
    says nothing is the kind of thing somebody debugs for an hour. ``config`` is the exception: it
    prints the stray key itself, as a key, so it passes a ``narrate`` that says nothing.

    Both the service run and the store verbs read the configuration through here, which is what
    makes it the one place a malformed password - no value, or not text - is refused for both,
    whatever database the command then opens. It is also where a required setting a layer wrote as
    ``null`` becomes a :class:`GivenAsNull`, because the configuration's provenance - which layer
    wrote it - is in hand only here.
    """
    for stray in unknown_settings(config):
        section, _, key = stray.partition(".")
        narrate("config", f"ignored: [{section}] has no setting called {key!r}")
    found = service_settings(config)
    _refuse_a_malformed_password(found)
    for name in _NULL_IS_REFUSED_BY_ITS_PLACE:
        if name in found and found[name] is None:
            found[name] = GivenAsNull(where=_written_in(name, config.origin(config_path_of(name))))
    return found


def _adapter_for_declared_type(field_name: str) -> TypeAdapter[Any]:
    """An adapter for the field's own declared type, refusing the one shape pydantic leaves room for and we do not.

    :class:`~pydantic.fields.FieldInfo.annotation` is typed ``TypeForm[Any] | None`` because pydantic
    also models a field built with no annotation at all - a case this record never produces, every
    field here is declared with a real type. Reading ``None`` back would be a programming error, not
    a value to pass on, so it is refused by name here rather than reaching :class:`TypeAdapter` as an
    untyped ``None`` the type checker cannot narrow.

    The adapter is built here, rather than the annotation handed back, because the annotation's
    type has no name this module can write: pydantic declares it with ``typing_extensions.TypeForm``,
    which is ``typing.TypeForm`` at runtime but a different type to pyright (typeshed's
    ``typing_extensions`` stub declares its own).
    """
    annotation = ServiceOptionsInput.model_fields[field_name].annotation
    if annotation is None:
        message = f"{field_name!r} on ServiceOptionsInput has no declared annotation"
        raise AssertionError(message)
    return TypeAdapter[Any](annotation)


_AS_THE_RUN_READS_THEM: Mapping[str, TypeAdapter[Any]] = {
    field_name: _adapter_for_declared_type(field_name) for field_name in (*_PREFERENCE_FIELDS, *_SHELF_ORDER_FIELDS)
}
"""Each preference field's and shelf-order field's own pydantic type, taken off
:class:`ServiceOptionsInput` rather than written out again, so ``prefs`` and ``library show``
coerce a layered value exactly as the service run does."""


def _as_the_run_reads_it(field_name: str, value: object) -> object:
    """A layered value coerced by the record field's own pydantic type, or as it came if that fails.

    The environment layer keeps a number as TEXT unless it reads back identically (lib_layered_config
    6.0.0), so ``...WINDOW_S=0.80`` - the variable ``50-dialling.toml`` itself names, with a
    trailing zero - arrives as ``"0.80"``. The service run has always read that as 0.8, through
    pydantic's lax parsing; handed to the preference rule raw, the same value made every ``prefs``
    verb refuse it. The coercion is done HERE, at the edge that reads the files, and the rule stays
    strict: a stored row or a typed ``prefs set`` value is JSON and never text standing in for a
    number.

    A value the type cannot read is passed on unchanged, so the preference rule refuses it in its
    own words ("must be a number, not str") rather than in pydantic's.
    """
    try:
        return _AS_THE_RUN_READS_THEM[field_name].validate_python(value)
    except ValidationError:
        return value


def layered_shelf_order(configured: Mapping[str, Any]) -> ShelfOrder:
    """The shelf order as the config layers give it, checked by the rule the service's record uses.

    What ``library show`` resolves a short rank with. It reads only the three settings, so a host
    with no bind address configured can still ask what a number plays. A setting no layer sets takes
    the record's own default, read off the class.
    """
    defaults = {field.name: field.default for field in dataclasses.fields(ServiceOptions)}
    values = {name: _as_the_run_reads_it(name, configured.get(name, defaults[name])) for name in _SHELF_ORDER_FIELDS}
    return shelf_order_or_refuse(
        house_countries=cast("tuple[str, ...]", values["library_house_countries"]),
        world_floor=cast("int", values["library_world_floor"]),
        country_floor=cast("int", values["library_country_floor"]),
    )


def layered_preferences(configured: Mapping[str, Any]) -> HousePreferences:
    """The six preferences as the config layers give them, each checked by the preference rule.

    What ``prefs`` lays the stored rows over. It reads only these six fields, so a host that has
    no bind address configured can still list and change its preferences. A field no layer sets
    takes the record's own default, read off the class so there is no second copy of it. Each
    value is first read as the service run reads it (:func:`_as_the_run_reads_it`), so the two can
    never disagree about what a layer said.
    """
    defaults = {field.name: field.default for field in dataclasses.fields(ServiceOptions)}
    values: dict[str, Any] = {}
    for field_name in _PREFERENCE_FIELDS:
        name = PreferenceName(config_path_of(field_name))
        raw = configured.get(field_name, defaults[field_name])
        values[field_name] = preference_or_refuse(name, _as_the_run_reads_it(field_name, raw))
    return HousePreferences(
        window_s=values["dial_window_s"],
        hold_threshold_s=values["hold_threshold_s"],
        rewind_s=values["mpd_rewind_s"],
        fade_s=values["fade_s"],
        consoles_allowed=values["consoles_allowed"],
        idle_off_min=values["idle_off_min"],
    )
