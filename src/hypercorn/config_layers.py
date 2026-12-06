"""Explicit layered configuration loading, preview and provenance.

Operations usually read configuration from three places, in ascending
precedence:

* ``base`` -- the foundational configuration file (the ``--config`` file);
* ``runtime`` -- the override present at the runtime/deployment location;
* ``cli`` -- the small set of fields explicitly passed on the command line.

The historical ``Config`` entry points (``from_toml``, ``from_pyfile``,
``from_object`` and ``from_mapping``) each build a ``Config`` directly and
do not record where a value came from.  This module adds an explicit layered
entry point, :func:`preview_config`, which returns a :class:`LayeredConfig`
preview.  Besides the normalized final :class:`~hypercorn.config.Config` it
records, for every field, the layer that adopted the value, the original
declarations at every layer and the lower-layer values that were shadowed.

Three distinct mentions are modelled per layer:

* an empty list declaration (``server_names = []``) is an *explicit clear*
  of a list inherited from a lower layer (``CLEARED``);
* the :data:`WITHDRAW` marker (or :meth:`ConfigLayer.withdraw`) retracts a
  layer's own override so resolution falls through to the lower layer
  (``WITHDRAWN``);
* a key absent from a layer is simply *not mentioned* (``ABSENT``) and the
  lower value is inherited.

A preview is read-only: it never activates a configuration.
:func:`publish_preview` (or :meth:`LayeredConfig.publish`) validates the
preview and only hands a valid configuration to an activation callable
(:func:`hypercorn.run.run` by default, easily replaced by a local stub in
tests).  An invalid preview leaves the currently effective configuration
untouched.
"""

from __future__ import annotations

import importlib
import importlib.util
import json
import os
import types
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

from .config import Config
from .run import run

try:  # pragma: no cover - tomllib is stdlib on Python 3.11+
    import tomllib
except ModuleNotFoundError:  # pragma: no cover
    import tomli as tomllib  # type: ignore[no-redef]

#: Canonical layer names, low to high precedence.
BASE_LAYER = "base"
RUNTIME_LAYER = "runtime"
CLI_LAYER = "cli"
DEFAULT_LAYER = "default"

#: Aliases accepted when naming the runtime override layer.
RUNTIME_LAYER_ALIASES = ("override", "runtime_location", "deployment")
#: Aliases accepted when naming the command line layer.
CLI_LAYER_ALIASES = ("command_line", "commandline", "argv")


class _AbsentSentinel:
    """Marker for a key that is not mentioned by a layer."""

    __slots__ = ()

    def __repr__(self) -> str:
        return "<ABSENT>"


ABSENT = _AbsentSentinel()


class _WithdrawSentinel:
    """Marker that a layer explicitly retracts its own override of a field."""

    __slots__ = ()

    def __repr__(self) -> str:
        return "<WITHDRAW>"


#: Declare this value in a layer mapping to withdraw that layer's override.
WITHDRAW = _WithdrawSentinel()
#: Aliases for :data:`WITHDRAW`.
WITHDRAW_OVERRIDE = WITHDRAW
WITHDRAWAL = WITHDRAW
UNSET = WITHDRAW
REMOVE = WITHDRAW
RETRACT = WITHDRAW


class _ClearSentinel:
    """Marker that explicitly clears a list field (resolves to ``[]``)."""

    __slots__ = ()

    def __repr__(self) -> str:
        return "<CLEAR>"


#: Declare this value in a layer mapping to explicitly clear a list field.
CLEAR = _ClearSentinel()


class DeclarationState:
    """How a single layer mentions a field."""

    ABSENT = "absent"
    DECLARED = "declared"
    CLEARED = "cleared"
    WITHDRAWN = "withdrawn"


class ResolutionStatus:
    """How the final value of a field was resolved."""

    DEFAULT = "default"
    DECLARED = "declared"
    OVERRIDDEN = "overridden"
    CLEARED = "cleared"


#: Worker class names accepted by :func:`hypercorn.run.run`.
SUPPORTED_WORKER_CLASSES = ("asyncio", "uvloop", "trio")

#: Configuration fields that hold ordered lists and support explicit clearing.
LIST_FIELDS = frozenset(
    {
        "bind",
        "insecure_bind",
        "quic_bind",
        "server_names",
        "alpn_protocols",
        "alt_svc_headers",
    }
)


class ConfigPreviewError(RuntimeError):
    """Raised when an invalid preview is published with ``raise_on_error``."""

    def __init__(self, preview: LayeredConfig) -> None:
        self.preview = preview
        self.issues = preview.errors
        details = "; ".join(str(issue) for issue in self.issues)
        super().__init__(f"Refusing to publish invalid configuration preview: {details}")


@dataclass(frozen=True)
class ConfigIssue:
    """A structured validation finding for a layered preview."""

    code: str
    message: str
    severity: str = "error"
    fields: tuple[str, ...] = ()
    layer: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "code": self.code,
            "message": self.message,
            "severity": self.severity,
            "fields": list(self.fields),
            "layer": self.layer,
        }

    def __str__(self) -> str:
        location = f"[{', '.join(self.fields)}] " if self.fields else ""
        layer = f" (layer={self.layer})" if self.layer else ""
        return f"[{self.code}] {location}{self.message}{layer}"


@dataclass
class FieldDeclaration:
    """One layer's mention of a single field."""

    layer: str
    field: str
    state: str
    raw: Any = None
    value: Any = None
    source: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "layer": self.layer,
            "field": self.field,
            "state": self.state,
            "raw": _json_safe(self.raw),
            "value": _json_safe(self.value),
            "source": self.source,
        }


@dataclass
class OverriddenValue:
    """A lower-layer effective declaration shadowed by the adopted layer."""

    layer: str
    raw: Any
    value: Any
    state: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "layer": self.layer,
            "raw": _json_safe(self.raw),
            "value": _json_safe(self.value),
            "state": self.state,
        }


@dataclass
class FieldTrace:
    """Provenance and resolution result for one configuration field."""

    field: str
    value: Any
    adopted_layer: str
    status: str
    raw: Any = None
    declarations: list[FieldDeclaration] = field(default_factory=list)
    overridden_values: list[OverriddenValue] = field(default_factory=list)
    known: bool = True

    @property
    def is_cleared(self) -> bool:
        """True when the adopted declaration explicitly emptied a list."""
        return self.status == ResolutionStatus.CLEARED

    @property
    def was_withdrawn(self) -> bool:
        """True when any layer explicitly withdrew its override of the field."""
        return any(
            declaration.state == DeclarationState.WITHDRAWN
            for declaration in self.declarations
        )

    @property
    def state(self) -> str:
        """Alias for the resolution :attr:`status`."""
        return self.status

    #: Short alias for :attr:`state` / :attr:`status`.
    kind = state

    @property
    def overridden_value(self) -> Any:
        """The immediately shadowed lower-layer normalized value, if any."""
        if self.overridden_values:
            return self.overridden_values[-1].value
        return None

    @property
    def name(self) -> str:
        """Alias for :attr:`field`."""
        return self.field

    @property
    def final_value(self) -> Any:
        """Alias for the normalized final :attr:`value`."""
        return self.value

    @property
    def layer(self) -> str:
        """Alias for :attr:`adopted_layer`."""
        return self.adopted_layer

    @property
    def source_layer(self) -> str:
        """Alias for :attr:`adopted_layer`."""
        return self.adopted_layer

    @property
    def winning_layer(self) -> str:
        """Alias for :attr:`adopted_layer`."""
        return self.adopted_layer

    @property
    def original_value(self) -> Any:
        """Alias for :attr:`overridden_value`."""
        return self.overridden_value

    @property
    def previous_value(self) -> Any:
        """Alias for :attr:`overridden_value`."""
        return self.overridden_value

    @property
    def overridden(self) -> list[OverriddenValue]:
        """Alias for :attr:`overridden_values`."""
        return self.overridden_values

    def compare(self) -> dict[str, dict[str, Any]]:
        """Return every layer's declaration as ``layer -> raw/value/state``."""
        return {
            declaration.layer: {
                "raw": declaration.raw,
                "value": declaration.value,
                "state": declaration.state,
            }
            for declaration in self.declarations
        }

    def to_dict(self) -> dict[str, Any]:
        return {
            "field": self.field,
            "value": _json_safe(self.value),
            "raw": _json_safe(self.raw),
            "adopted_layer": self.adopted_layer,
            "status": self.status,
            "known": self.known,
            "is_cleared": self.is_cleared,
            "was_withdrawn": self.was_withdrawn,
            "overridden_value": _json_safe(self.overridden_value),
            "overridden_values": [item.to_dict() for item in self.overridden_values],
            "declarations": [item.to_dict() for item in self.declarations],
        }

    def format_line(self) -> str:
        if self.status == ResolutionStatus.DEFAULT:
            return f"  {self.field}: {_repr(self.value)} (default)"
        suffix = ""
        if self.is_cleared:
            suffix = ", explicit clear"
        elif self.status == ResolutionStatus.OVERRIDDEN:
            suffix = ", overrides lower layer"
        return (
            f"  {self.field}: final={_repr(self.value)} "
            f"adopted_by={self.adopted_layer} status={self.status}{suffix}"
        )


@dataclass
class ActivationResult:
    """Outcome of attempting to publish a preview through an activator."""

    published: bool
    preview: LayeredConfig
    result: Any = None
    error: ConfigPreviewError | None = None

    @property
    def config(self) -> Config:
        return self.preview.config

    def __bool__(self) -> bool:
        return self.published


class ConfigLayer:
    """A named, ordered collection of raw configuration declarations."""

    def __init__(
        self,
        name: str,
        declarations: Mapping[str, Any] | None = None,
        *,
        source: str | None = None,
    ) -> None:
        self.name = name
        self.source = source
        self.declarations: dict[str, Any] = dict(declarations or {})

    @classmethod
    def from_mapping(
        cls,
        mapping: Mapping[str, Any] | None,
        name: str = RUNTIME_LAYER,
        *,
        source: str | None = "<mapping>",
    ) -> ConfigLayer:
        return cls(name, mapping or {}, source=source)

    @classmethod
    def from_path(
        cls, path: str | os.PathLike[str], *, name: str | None = None
    ) -> ConfigLayer:
        source = os.fspath(path)
        declarations = load_declarations(source)
        layer_name = name or _layer_name_for_source(source)
        return cls(layer_name, declarations, source=source)

    @classmethod
    def from_source(cls, source: Any, *, name: str) -> ConfigLayer:
        """Build a layer from a path, mapping, ``Config`` or another layer."""
        if isinstance(source, ConfigLayer):
            return ConfigLayer(source.name, source.declarations, source=source.source)
        if source is None:
            return cls(name, {}, source=None)
        if isinstance(source, str):
            declarations = load_declarations(source)
            return cls(name, declarations, source=source)
        if isinstance(source, Config):
            return cls(name, _config_to_mapping(source), source="<Config>")
        if isinstance(source, Mapping):
            return cls(name, source, source="<mapping>")
        raise TypeError(
            "A configuration layer must be a path, mapping, Config or ConfigLayer, "
            f"got {type(source).__name__}"
        )

    def declare(self, field: str, value: Any) -> ConfigLayer:
        """Set (or re-declare) a field on this layer and return self."""
        self.declarations[field] = value
        return self

    def withdraw(self, field: str) -> ConfigLayer:
        """Withdraw this layer's override of ``field`` by removing it."""
        self.declarations.pop(field, None)
        return self

    retract = withdraw

    def declaration_for(self, field: str) -> FieldDeclaration:
        if field not in self.declarations:
            return FieldDeclaration(
                self.name, field, DeclarationState.ABSENT, source=self.source
            )
        raw = self.declarations[field]
        if raw is WITHDRAW:
            return FieldDeclaration(
                self.name,
                field,
                DeclarationState.WITHDRAWN,
                raw=WITHDRAW,
                value=WITHDRAW,
                source=self.source,
            )
        normalized = normalize_declaration(field, raw)
        if raw is CLEAR or (
            field in LIST_FIELDS and isinstance(normalized, list) and len(normalized) == 0
        ):
            return FieldDeclaration(
                self.name,
                field,
                DeclarationState.CLEARED,
                raw=raw,
                value=[] if raw is CLEAR else normalized,
                source=self.source,
            )
        return FieldDeclaration(
            self.name,
            field,
            DeclarationState.DECLARED,
            raw=raw,
            value=normalized,
            source=self.source,
        )

    def __repr__(self) -> str:
        return (
            f"ConfigLayer(name={self.name!r}, declarations={len(self.declarations)}, "
            f"source={self.source!r})"
        )


@dataclass
class LayeredConfig:
    """The result of merging the ordered layers and recording provenance."""

    config: Config
    layers: list[ConfigLayer]
    traces: dict[str, FieldTrace]
    issues: list[ConfigIssue]
    warnings: list[ConfigIssue]
    application_path: str | None = None

    @property
    def ok(self) -> bool:
        """True when there are no error-severity validation issues."""
        return not any(issue.severity == "error" for issue in self.issues)

    @property
    def valid(self) -> bool:
        """Alias for :attr:`ok`."""
        return self.ok

    @property
    def errors(self) -> list[ConfigIssue]:
        return [issue for issue in self.issues if issue.severity == "error"]

    def trace(self, field: str) -> FieldTrace:
        return self.traces[field]

    def field_trace(self, field: str) -> FieldTrace:
        return self.traces[field]

    @property
    def fields(self) -> dict[str, FieldTrace]:
        """Alias for :attr:`traces` keyed by field name."""
        return self.traces

    def report(self, *, include_untouched: bool = False) -> str:
        return render_report(self, include_untouched=include_untouched)

    def to_dict(self) -> dict[str, Any]:
        return preview_to_dict(self)

    def to_json(self, indent: int | None = 2) -> str:
        return json.dumps(self.to_dict(), indent=indent, default=_json_default)

    def raise_for_errors(self) -> None:
        if not self.ok:
            raise ConfigPreviewError(self)

    def publish(
        self,
        activator: Callable[[Config], Any] | None = None,
        *,
        raise_on_error: bool = False,
    ) -> ActivationResult:
        """Validate and activate this preview via ``activator``."""
        return publish_preview(
            self, activator=activator, raise_on_error=raise_on_error
        )

    #: Verb alias for :meth:`publish`.
    activate = publish


class ConfigurationRelease:
    """Holds the currently effective config and gates new releases.

    A preview is built independently; :meth:`publish` only updates
    :attr:`active_config` (and calls the activator) when the preview is
    valid.  With a stub activator this mirrors an operations release where a
    rejected preview leaves the running configuration in place.
    """

    def __init__(self, activator: Callable[[Config], Any] | None = None) -> None:
        self._activator = activator or default_activator
        self._active_config: Config | None = None

    @property
    def active_config(self) -> Config | None:
        return self._active_config

    def preview(self, *args: Any, **kwargs: Any) -> LayeredConfig:
        return preview_config(*args, **kwargs)

    def publish(
        self, preview: LayeredConfig, *, raise_on_error: bool = False
    ) -> ActivationResult:
        result = publish_preview(
            preview, activator=self._activator, raise_on_error=raise_on_error
        )
        if result.published:
            self._active_config = preview.config
        return result

    #: Verb alias for :meth:`publish`.
    activate = publish


def preview_config(
    base: Any = None,
    runtime: Any = None,
    cli: Mapping[str, Any] | None = None,
    *,
    override: Any = None,
    command_line: Mapping[str, Any] | None = None,
    layers: Sequence[ConfigLayer] | None = None,
    application_path: str | None = None,
    validate: bool = True,
    base_name: str = BASE_LAYER,
    runtime_name: str = RUNTIME_LAYER,
    cli_name: str = CLI_LAYER,
) -> LayeredConfig:
    """Build a read-only layered configuration preview.

    Arguments:
        base: The foundational layer -- a path (TOML/``.py``/``python:``/
            ``file:``), a mapping, a :class:`Config` or a :class:`ConfigLayer`.
        runtime: The runtime-location override layer, same accepted sources.
            The keyword ``override`` is accepted as an alias.
        cli: The explicit command-line fields as a mapping of config field
            names to values.  The keyword ``command_line`` is an alias.
        layers: Fully constructed ordered layers; when given the ``base``,
            ``runtime`` and ``cli`` arguments are ignored.
        application_path: The ASGI application path, normally the positional
            CLI application argument.
        validate: Run structured validation and attach issues to the preview.
        base_name/runtime_name/cli_name: Override the canonical layer names.

    Returns:
        A :class:`LayeredConfig` with the merged ``Config`` and per-field
        provenance traces.
    """
    if override is not None:
        runtime = override
    if command_line is not None:
        cli = command_line

    if layers is None:
        layers = [
            ConfigLayer.from_source(base, name=base_name),
            ConfigLayer.from_source(runtime, name=runtime_name),
            ConfigLayer.from_source(cli, name=cli_name),
        ]
    layers = list(layers)

    config = Config()
    for layer in layers:
        for key, raw in layer.declarations.items():
            if raw is WITHDRAW:
                continue
            normalized = normalize_declaration(key, raw)
            try:
                setattr(config, key, normalized)
            except AttributeError:
                pass

    if application_path is not None:
        config.application_path = application_path

    traces = _build_traces(config, layers)
    issues: list[ConfigIssue] = []
    warnings: list[ConfigIssue] = []
    if validate:
        issues.extend(validate_config(config))
        known_fields = set(CONFIG_FIELDS)
        for layer in layers:
            for key in layer.declarations:
                if key not in known_fields and key != "application_path":
                    warnings.append(
                        ConfigIssue(
                            code="unknown_config_field",
                            message=(
                                f"Field {key!r} from layer {layer.name!r} is not a "
                                "known Hypercorn Config attribute and will be ignored"
                            ),
                            severity="warning",
                            fields=(key,),
                            layer=layer.name,
                        )
                    )

    return LayeredConfig(
        config=config,
        layers=layers,
        traces=traces,
        issues=issues + warnings,
        warnings=warnings,
        application_path=application_path,
    )


#: Convenience aliases for the explicit layered entry point.
build_layered_config = preview_config
load_layered_config = preview_config
load_config_layers = preview_config
load_layers = preview_config
layered_preview = preview_config
preview_layered_config = preview_config
preview = preview_config
preview_layers = preview_config
create_preview = preview_config
resolve_layered_config = preview_config


def publish_preview(
    preview: LayeredConfig,
    *,
    activator: Callable[[Config], Any] | None = None,
    raise_on_error: bool = False,
) -> ActivationResult:
    """Publish a valid preview through ``activator`` (default :func:`run`).

    Invalid previews are never activated: the activator is not called and the
    currently effective configuration remains in place.
    """
    if not preview.ok:
        error = ConfigPreviewError(preview)
        if raise_on_error:
            raise error
        return ActivationResult(published=False, preview=preview, error=error)

    activate = activator if activator is not None else default_activator
    outcome = activate(preview.config)
    return ActivationResult(published=True, preview=preview, result=outcome)


activate_preview = publish_preview
apply_preview = publish_preview
release_preview = publish_preview


def default_activator(config: Config) -> Any:
    """The production activation path: :func:`hypercorn.run.run`.

    The module-level ``run`` binding is intentionally used so tests can
    ``monkeypatch.setattr("hypercorn.config_layers.run", stub)`` to install a
    local activation double.
    """
    return run(config)


def validate_config(config: Config) -> list[ConfigIssue]:
    """Validate the merged configuration, returning structured issues.

    These checks mirror the guards in :mod:`hypercorn.run` and add explicit
    worker-count/type checks so a preview can report combination errors
    before anything is activated.
    """
    issues: list[ConfigIssue] = []

    workers = getattr(config, "workers", 1)
    if isinstance(workers, bool) or not isinstance(workers, int):
        issues.append(
            ConfigIssue(
                code="invalid_workers",
                message=f"workers must be an integer, got {workers!r}",
                fields=("workers",),
            )
        )
    elif workers < 0:
        issues.append(
            ConfigIssue(
                code="invalid_workers",
                message=f"workers must be a non-negative integer, got {workers}",
                fields=("workers",),
            )
        )

    worker_class = getattr(config, "worker_class", "asyncio")
    if worker_class not in SUPPORTED_WORKER_CLASSES:
        issues.append(
            ConfigIssue(
                code="unknown_worker_class",
                message=f"No worker of class {worker_class} exists",
                fields=("worker_class",),
            )
        )

    if getattr(config, "use_reloader", False) and workers == 0:
        issues.append(
            ConfigIssue(
                code="reload_without_workers",
                message="Cannot reload without workers",
                fields=("workers", "use_reloader"),
            )
        )

    server_names = getattr(config, "server_names", [])
    if not isinstance(server_names, list):
        issues.append(
            ConfigIssue(
                code="invalid_server_names",
                message=(
                    "server_names must be a list of hostnames, got "
                    f"{server_names!r}"
                ),
                fields=("server_names",),
            )
        )

    return issues


def normalize_declaration(field: str, value: Any) -> Any:
    """Normalize a raw layer declaration the way Config setters do."""
    if value is WITHDRAW:
        return value
    if value is CLEAR:
        return []
    if field in LIST_FIELDS:
        if isinstance(value, str):
            return [value]
        if isinstance(value, (list, tuple)):
            return list(value)
    if field == "root_path" and isinstance(value, str):
        return value.rstrip("/")
    return value


def load_declarations(source: Any) -> dict[str, Any]:
    """Load the raw declared mapping from a path/identifier/mapping/config."""
    if source is None:
        return {}
    if isinstance(source, ConfigLayer):
        return dict(source.declarations)
    if isinstance(source, Config):
        return _config_to_mapping(source)
    if isinstance(source, Mapping):
        return dict(source)
    if isinstance(source, str):
        return _load_string_source(source)
    raise TypeError(f"Unsupported configuration source: {type(source).__name__}")


def _load_string_source(source: str) -> dict[str, Any]:
    if source.startswith("python:"):
        return _load_python_object_mapping(source[len("python:") :])
    if source.startswith("file:"):
        return _load_python_file_mapping(source[len("file:") :])
    if source.startswith("toml:"):
        return _load_toml_mapping(source[len("toml:") :])
    if source.endswith(".py"):
        return _load_python_file_mapping(source)
    return _load_toml_mapping(source)


def _load_toml_mapping(path: str) -> dict[str, Any]:
    with open(path, "rb") as file_:
        data = tomllib.load(file_)
    if not isinstance(data, dict):
        raise ValueError(f"TOML configuration {path!r} must contain a table")
    return dict(data)


def _load_python_file_mapping(filename: str) -> dict[str, Any]:
    file_path = os.fspath(filename)
    spec = importlib.util.spec_from_file_location("hypercorn_layer_config", file_path)
    if spec is None or spec.loader is None:
        raise ImportError(f"Unable to load Python configuration file {filename!r}")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return _public_object_mapping(module)


def _load_python_object_mapping(instance: str) -> dict[str, Any]:
    try:
        loaded = importlib.import_module(instance)
    except ImportError:
        path, _, attribute = instance.rpartition(".")
        if not path:
            raise
        module = importlib.import_module(path)
        loaded = getattr(module, attribute)
    return _public_object_mapping(loaded)


def _public_object_mapping(instance: object) -> dict[str, Any]:
    return {
        key: getattr(instance, key)
        for key in dir(instance)
        if not isinstance(getattr(instance, key), types.ModuleType)
        and not key.startswith("__")
    }


def _config_to_mapping(config: Config) -> dict[str, Any]:
    """Snapshot explicitly assigned instance state of a ``Config``.

    Class-level defaults are not part of ``vars(config)``, so only values a
    caller actually assigned are returned.  Property-backed private storage
    is mapped back to its public field name.
    """
    private_to_public = {
        "_bind": "bind",
        "_insecure_bind": "insecure_bind",
        "_quic_bind": "quic_bind",
        "_root_path": "root_path",
    }
    mapping: dict[str, Any] = {}
    for key, value in vars(config).items():
        public = private_to_public.get(key, key)
        if public.startswith("_") or public == "_log":
            continue
        mapping[public] = value
    return mapping


def _layer_name_for_source(source: str) -> str:
    lowered = source.lower()
    if "runtime" in lowered or "override" in lowered:
        return RUNTIME_LAYER
    if "cli" in lowered or "command" in lowered:
        return CLI_LAYER
    return BASE_LAYER


def _build_traces(config: Config, layers: list[ConfigLayer]) -> dict[str, FieldTrace]:
    declared_fields: set[str] = set()
    for layer in layers:
        declared_fields.update(layer.declarations.keys())
    field_names = sorted(set(CONFIG_FIELDS) | declared_fields)

    traces: dict[str, FieldTrace] = {}
    for field in field_names:
        declarations = [layer.declaration_for(field) for layer in layers]
        effective_indexes = [
            index
            for index, declaration in enumerate(declarations)
            if declaration.state in (DeclarationState.DECLARED, DeclarationState.CLEARED)
        ]
        known = field in CONFIG_FIELDS

        if not effective_indexes:
            trace = FieldTrace(
                field=field,
                value=_read_final_value(config, field),
                adopted_layer=DEFAULT_LAYER,
                status=ResolutionStatus.DEFAULT,
                raw=None,
                declarations=declarations,
                known=known,
            )
        else:
            winner_index = effective_indexes[-1]
            winner = declarations[winner_index]
            lower_effective = [
                declarations[index] for index in effective_indexes if index < winner_index
            ]
            overridden = [
                OverriddenValue(
                    layer=declaration.layer,
                    raw=declaration.raw,
                    value=declaration.value,
                    state=declaration.state,
                )
                for declaration in lower_effective
            ]
            if winner.state == DeclarationState.CLEARED:
                status = ResolutionStatus.CLEARED
            elif lower_effective:
                status = ResolutionStatus.OVERRIDDEN
            else:
                status = ResolutionStatus.DECLARED
            trace = FieldTrace(
                field=field,
                value=_read_final_value(config, field, fallback=winner.value),
                adopted_layer=winner.layer,
                status=status,
                raw=winner.raw,
                declarations=declarations,
                overridden_values=overridden,
                known=known,
            )
        traces[field] = trace
    return traces


def _read_final_value(config: Config, field: str, fallback: Any = None) -> Any:
    try:
        return getattr(config, field)
    except AttributeError:
        return fallback


def _config_field_names() -> tuple[str, ...]:
    names: set[str] = set()
    for name in dir(Config):
        if name.startswith("_"):
            continue
        attribute = getattr(Config, name, None)
        if callable(attribute):
            continue
        if isinstance(attribute, property) and attribute.fset is None:
            continue
        names.add(name)
    return tuple(sorted(names))


#: Public, settable Config field names used for the provenance grid.
CONFIG_FIELDS: tuple[str, ...] = _config_field_names()


def render_report(preview: LayeredConfig, *, include_untouched: bool = False) -> str:
    lines: list[str] = []
    lines.append("Hypercorn layered configuration preview")
    lines.append("=" * 44)
    lines.append("Layers (lowest -> highest precedence):")
    for index, layer in enumerate(preview.layers, start=1):
        source = layer.source or "-"
        lines.append(
            f"  {index}. {layer.name:<12} declarations={len(layer.declarations):<3} "
            f"source={source}"
        )

    error_count = len(preview.errors)
    warning_count = len(preview.warnings)
    if preview.ok:
        verdict = "VALID"
    else:
        verdict = f"INVALID ({error_count} error(s))"
    lines.append("")
    lines.append(f"Verdict: {verdict}; warnings: {warning_count}")

    mentioned = [
        trace
        for trace in preview.traces.values()
        if include_untouched
        or any(
            declaration.state != DeclarationState.ABSENT
            for declaration in trace.declarations
        )
    ]
    lines.append("")
    lines.append("Field provenance:")
    for trace in mentioned:
        lines.append(f"  {trace.field}")
        lines.append(f"    final value : {_repr(trace.value)}")
        lines.append(
            f"    adopted by  : {trace.adopted_layer} (status={trace.status})"
        )
        if trace.raw is not None or trace.status != ResolutionStatus.DEFAULT:
            lines.append(f"    raw at win  : {_repr(trace.raw)}")
        if trace.overridden_values:
            chain = "; ".join(
                f"{item.layer}={_repr(item.value)}[{item.state}]"
                for item in trace.overridden_values
            )
            lines.append(f"    overridden  : {chain}")
        per_layer = "; ".join(
            f"{declaration.layer}={_declaration_repr(declaration)}"
            for declaration in trace.declarations
        )
        lines.append(f"    per layer   : {per_layer}")

    if preview.issues:
        lines.append("")
        lines.append("Findings:")
        for issue in preview.issues:
            lines.append(f"  - {issue}")

    lines.append("")
    if preview.ok:
        lines.append(
            "Preview is valid; publish with preview.publish(activator=...) to activate."
        )
    else:
        lines.append(
            "Preview rejected; the currently effective configuration remains active. "
            "Fix the input and preview again before publishing."
        )
    return "\n".join(lines)


def preview_to_dict(preview: LayeredConfig) -> dict[str, Any]:
    return {
        "ok": preview.ok,
        "valid": preview.ok,
        "application_path": preview.application_path,
        "layers": [
            {
                "name": layer.name,
                "source": layer.source,
                "declarations": {
                    key: _json_safe(value) for key, value in layer.declarations.items()
                },
            }
            for layer in preview.layers
        ],
        "traces": {name: trace.to_dict() for name, trace in preview.traces.items()},
        "issues": [issue.to_dict() for issue in preview.issues],
        "errors": [issue.to_dict() for issue in preview.errors],
        "warnings": [issue.to_dict() for issue in preview.warnings],
    }


def _declaration_repr(declaration: FieldDeclaration) -> str:
    if declaration.state == DeclarationState.ABSENT:
        return "<absent>"
    if declaration.state == DeclarationState.WITHDRAWN:
        return "<withdrawn>"
    if declaration.state == DeclarationState.CLEARED:
        return f"{_repr(declaration.raw)}[cleared]"
    return f"{_repr(declaration.raw)}[{declaration.state}]"


def _repr(value: Any) -> str:
    if value is WITHDRAW:
        return "<WITHDRAW>"
    if value is CLEAR:
        return "<CLEAR>"
    if isinstance(value, str):
        return repr(value)
    return repr(value)


def _json_safe(value: Any) -> Any:
    if value is WITHDRAW:
        return "WITHDRAW"
    if value is CLEAR:
        return "CLEAR"
    if isinstance(value, (str, int, float, bool)) or value is None:
        return value
    if isinstance(value, Mapping):
        return {str(key): _json_safe(item) for key, item in value.items()}
    if isinstance(value, (list, tuple, set)):
        return [_json_safe(item) for item in value]
    return repr(value)


def _json_default(value: Any) -> Any:
    return _json_safe(value)


# Re-exported for callers that prefer the ``Layer`` naming.
Layer = ConfigLayer
ConfigPreview = LayeredConfig
LayeredPreview = LayeredConfig
PreviewResult = LayeredConfig
format_preview = render_report
