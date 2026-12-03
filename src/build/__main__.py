# SPDX-License-Identifier: MIT

from __future__ import annotations


__lazy_modules__ = {
    'argparse',
    'build',
    'build._compat.tarfile',
    'build._exceptions',
    'build._util',
    'build.env',
    'functools',
    'hashlib',
    'json',
    'packaging.utils',
    'packaging.version',
    'pathlib',
    'platform',
    'pyproject_hooks',
    'shutil',
    'subprocess',
    'tempfile',
    'textwrap',
    'traceback',
    'warnings',
    'zipfile',
}

import argparse
import contextlib
import contextvars
import copy
import hashlib
import json
import os
import platform
import shutil
import subprocess
import sys
import tempfile
import textwrap
import traceback
import warnings
import zipfile

from collections.abc import Mapping, Sequence
from functools import partial
from pathlib import PurePosixPath
from types import MappingProxyType
from typing import NamedTuple, NoReturn, TextIO, TypedDict

import pyproject_hooks

from packaging.utils import InvalidSdistFilename, parse_sdist_filename
from packaging.version import InvalidVersion

import build
import build.env as _env

from build import ProjectBuilder, _ctx
from build._compat.tarfile import tarfile
from build._exceptions import (
    BuildBackendException,
    BuildException,
    ConfigSettingsMergeError,
    FailedProcessError,
)
from build._util import format_unmet_dependencies
from build.env import DefaultIsolatedEnv


TYPE_CHECKING = False

if TYPE_CHECKING:
    from collections.abc import Callable, Generator

    from build._types import ConfigSettings, Distribution, JSONValue, StrPath, SubprocessRunner


class _CliArgs:
    """The arguments :func:`main_parser` produces, typed for the rest of the module."""

    srcdir: str
    verbosity: int
    outdir: str | None
    distributions: list[Distribution] | None
    metadata: bool
    config_settings: list[str] | None
    config_json: str | None
    layered_config: bool
    config_merge_policies: list[str] | None
    installer: _env.Installer
    no_isolation: bool
    dependency_constraints_txt: str | None
    skip_dependency_check: bool
    sdist_extract_dir: str | None
    env_dir: str | None
    report: str | None


_COLORS = {
    'red': '\33[91m',
    'green': '\33[92m',
    'yellow': '\33[93m',
    'bold': '\33[1m',
    'dim': '\33[2m',
    'underline': '\33[4m',
    'reset': '\33[0m',
}
_NO_COLORS = dict.fromkeys(_COLORS, '')


_DEFAULT_STYLES = {'stdout': _COLORS, 'stderr': _COLORS}
_styles = contextvars.ContextVar('_styles', default=_DEFAULT_STYLES)


def _init_colors() -> None:
    match os.environ:
        case {'NO_COLOR': _, 'FORCE_COLOR': _}:
            warnings.warn('Both NO_COLOR and FORCE_COLOR environment variables are set, disabling color', stacklevel=2)
            _styles.set({'stdout': _NO_COLORS, 'stderr': _NO_COLORS})
        case {'NO_COLOR': _}:
            _styles.set({'stdout': _NO_COLORS, 'stderr': _NO_COLORS})
        case {'FORCE_COLOR': _}:
            _styles.set({'stdout': _COLORS, 'stderr': _COLORS})
        case _:
            _styles.set(
                {
                    'stdout': _COLORS if sys.stdout.isatty() else _NO_COLORS,
                    'stderr': _COLORS if sys.stderr.isatty() else _NO_COLORS,
                }
            )


def _cprint(fmt: str = '', msg: str = '', file: TextIO | None = None) -> None:
    stream = file or sys.stdout
    key = 'stderr' if stream is sys.stderr else 'stdout'
    print(fmt.format(msg, **_styles.get()[key]), file=file, flush=True)


def _showwarning(
    message: Warning | str,
    category: type[Warning],  # noqa: ARG001
    filename: str,  # noqa: ARG001
    lineno: int,  # noqa: ARG001
    file: TextIO | None = None,
    line: str | None = None,  # noqa: ARG001
) -> None:
    _cprint('{yellow}WARNING{reset} {}', str(message), file if file is not None else sys.stderr)


def _make_logger() -> _ctx.Logger:
    max_terminal_width = shutil.get_terminal_size().columns - 2
    if max_terminal_width <= 0:  # pragma: no cover
        max_terminal_width = 78

    fill = partial(textwrap.fill, subsequent_indent='  ', width=max_terminal_width)

    def emit(message: str, *, indent: str, style: str = '{}') -> None:
        for line in message.splitlines():
            _cprint(style, fill(line, initial_indent=indent), file=sys.stderr)

    # Nested so it cannot be called directly, bypassing the logger setup above.
    def log(message: str, *, kind: tuple[str, ...] | None = None) -> None:
        if _ctx.verbosity < -1:
            return
        match kind:
            case ('step', *_):
                first, _, rest = message.partition('\n')
                _cprint('{bold}{}{reset}', fill(first, initial_indent='* '), file=sys.stderr)
                emit(rest, indent='  ')
            case ('subprocess', 'cmd'):
                emit(message, indent='> ', style='{dim}{}{reset}')
            case ('subprocess', 'stdout' | 'stderr'):
                emit(message, indent='< ', style='{dim}{}{reset}')
            case _:
                emit(message, indent='  ')

    return log


def _setup_cli(*, verbosity: int) -> None:
    warnings.showwarning = _showwarning

    if platform.system() == 'Windows':
        try:
            import colorama

            colorama.init()
        except ModuleNotFoundError:
            pass

    _init_colors()

    _ctx.LOGGER.set(_make_logger())
    _ctx.VERBOSITY.set(verbosity)


def _error(msg: str, code: int = 1) -> NoReturn:  # pragma: no cover
    """
    Print an error message and exit. Will color the output when writing to a TTY.

    :param msg: Error message
    :param code: Error code
    """
    _cprint('{red}ERROR{reset} {}', msg, file=sys.stderr)
    raise SystemExit(code)


@contextlib.contextmanager
def _bootstrap_build_env(
    isolation: bool,
    srcdir: StrPath,
    distribution: Distribution,
    config_settings: ConfigSettings | None,
    skip_dependency_check: bool,
    dependency_constraints_txt: os.PathLike[str] | None,
    installer: _env.Installer,
    env_dir: str | None = None,
    runner: SubprocessRunner | None = None,
) -> Generator[ProjectBuilder]:
    runner = runner or pyproject_hooks.default_subprocess_runner
    if isolation:
        with DefaultIsolatedEnv(installer=installer, path=env_dir) as env:
            builder = ProjectBuilder.from_isolated_env(env, srcdir, runner=runner)

            install = partial(env.install, constraints_txt_path=dependency_constraints_txt)

            # first install the build dependencies
            install(builder.build_system_requires)
            # then get the extra required dependencies from the backend (which was installed in the call above :P)
            extra_requires = builder.get_requires_for_build(distribution, config_settings)
            install(extra_requires)

            _log_dependency_versions(env, builder.build_system_requires | extra_requires)

            yield builder

    else:
        builder = ProjectBuilder(srcdir, runner=runner)

        if not skip_dependency_check and (missing := builder.check_dependencies(distribution, config_settings)):
            _cprint()
            _error(format_unmet_dependencies(missing))

        yield builder


def _log_dependency_versions(env: DefaultIsolatedEnv, requirements: set[str]) -> None:
    if versions := env.installed_versions(requirements):
        _ctx.log(
            'Installed build dependency versions:\n'
            + '\n'.join(f'- {name}=={version}' for name, version in sorted(versions.items())),
            kind=('step',),
        )


def _build(
    isolation: bool,
    srcdir: StrPath,
    outdir: StrPath,
    distribution: Distribution,
    config_settings: ConfigSettings | None,
    skip_dependency_check: bool,
    dependency_constraints_txt: os.PathLike[str] | None,
    installer: _env.Installer,
    env_dir: str | None = None,
) -> str:
    with _bootstrap_build_env(
        isolation,
        srcdir,
        distribution,
        config_settings,
        skip_dependency_check,
        dependency_constraints_txt,
        installer,
        env_dir,
        pyproject_hooks.quiet_subprocess_runner if _ctx.verbosity < 0 else None,
    ) as builder:
        return builder.build(distribution, outdir, config_settings)


@contextlib.contextmanager
def _handle_build_error(*, env_dir: str | None, sdist_extract_dir: StrPath | None, isolation: bool) -> Generator[None]:
    try:
        yield
    except (BuildException, FailedProcessError) as e:
        _error(str(e))
    except BuildBackendException as e:
        hint = _build_failure_hint(env_dir, sdist_extract_dir, isolation=isolation)
        if isinstance(e.exception, subprocess.CalledProcessError):
            _cprint()
            _cprint('{yellow}TIP{reset} {}', hint, file=sys.stderr)
            _error(str(e))

        inner_exception = e.exception
        tb_lines = traceback.format_exception(inner_exception, limit=-1)
        tb = ''.join(tb_lines)
        _cprint('\n{dim}{}{reset}\n', tb.strip('\n'))
        _cprint('{yellow}TIP{reset} {}', hint, file=sys.stderr)
        _error(str(e))
    except Exception as e:  # pragma: no cover
        tb = traceback.format_exc().strip('\n')
        _cprint('\n{dim}{}{reset}\n', tb)
        _error(str(e))


def _build_failure_hint(env_dir: str | None, sdist_extract_dir: StrPath | None, *, isolation: bool) -> str:
    kept = [
        f'{label} at {os.fspath(path)}'
        for path, label in ((env_dir, 'the build environment'), (sdist_extract_dir, 'the extracted sources'))
        if path is not None
    ]
    if kept:
        action = f'inspect {" and ".join(kept)}'
    elif isolation:
        action = 'pass --env-dir and --sdist-extract-dir to keep the build environment and sources'
    else:
        action = 'pass --sdist-extract-dir to keep the extracted sources'
    docs = 'https://build.pypa.io/en/stable/how-to/troubleshooting.html#debug-a-failed-build'
    return f'{action}, then see {docs} for help debugging a failed build'


def _natural_language_list(elements: Sequence[str]) -> str:
    if len(elements) == 0:
        msg = 'no elements'
        raise IndexError(msg)
    if len(elements) == 1:
        return elements[0]
    return '{} and {}'.format(
        ', '.join(elements[:-1]),
        elements[-1],
    )


def build_package(
    srcdir: StrPath,
    outdir: StrPath,
    distributions: Sequence[Distribution],
    config_settings: ConfigSettings | None = None,
    isolation: bool = True,
    skip_dependency_check: bool = False,
    dependency_constraints_txt: os.PathLike[str] | None = None,
    installer: _env.Installer = 'pip',
    env_dir: str | None = None,
) -> list[str]:
    """
    Run the build process.

    :param srcdir: Source directory
    :param outdir: Output directory
    :param distribution: Distribution to build (sdist or wheel)
    :param config_settings: Configuration settings to be passed to the backend
    :param isolation: Isolate the build in a separate environment
    :param skip_dependency_check: Do not perform the dependency check
    :param env_dir: Location of the isolated build environment (a temporary directory is used when not set)
    """
    built: list[str] = []
    for distribution in distributions:
        out = _build(
            isolation,
            srcdir,
            outdir,
            distribution,
            config_settings,
            skip_dependency_check,
            dependency_constraints_txt,
            installer,
            env_dir,
        )
        built.append(os.path.basename(out))
    return built


def build_package_via_sdist(
    srcdir: StrPath,
    outdir: StrPath,
    distributions: Sequence[Distribution],
    config_settings: ConfigSettings | None = None,
    isolation: bool = True,
    skip_dependency_check: bool = False,
    dependency_constraints_txt: os.PathLike[str] | None = None,
    installer: _env.Installer = 'pip',
    sdist_extract_dir: StrPath | None = None,
    env_dir: str | None = None,
) -> list[str]:
    """
    Build a sdist and then the specified distributions from it.

    :param srcdir: Source directory
    :param outdir: Output directory
    :param distribution: Distribution to build (only wheel)
    :param config_settings: Configuration settings to be passed to the backend
    :param isolation: Isolate the build in a separate environment
    :param skip_dependency_check: Do not perform the dependency check
    :param sdist_extract_dir: Directory to extract the intermediate sdist into; a temporary directory is used and
        removed afterwards when ``None``
    :param env_dir: Location of the isolated build environment (a temporary directory is used when not set)
    """
    if 'sdist' in distributions:
        msg = 'Only binary distributions are allowed but sdist was specified'
        raise ValueError(msg)

    sdist = _build(
        isolation,
        srcdir,
        outdir,
        'sdist',
        config_settings,
        skip_dependency_check,
        dependency_constraints_txt,
        installer,
        env_dir,
    )

    sdist_name = os.path.basename(sdist)
    built: list[str] = []
    if distributions:
        with _extract_sdist(sdist, extract_dir=sdist_extract_dir) as extracted_srcdir:
            _ctx.log(f'Building {_natural_language_list(distributions)} from sdist', kind=('step',))
            for distribution in distributions:
                out = _build(
                    isolation,
                    extracted_srcdir,
                    outdir,
                    distribution,
                    config_settings,
                    skip_dependency_check,
                    dependency_constraints_txt,
                    installer,
                    env_dir,
                )
                built.append(os.path.basename(out))
    return [sdist_name, *built]


def _build_metadata(
    srcdir: StrPath,
    outdir: StrPath,  # noqa: ARG001
    distributions: Sequence[Distribution],  # noqa: ARG001
    config_settings: ConfigSettings | None = None,
    isolation: bool = True,
    skip_dependency_check: bool = False,
    dependency_constraints_txt: os.PathLike[str] | None = None,
    installer: _env.Installer = 'pip',
    env_dir: str | None = None,
) -> list[str]:
    if os.path.isfile(srcdir) and os.fspath(srcdir).lower().endswith('.whl'):
        _print_metadata(_wheel_metadata(srcdir))
        return []

    def run_subprocess(cmd: Sequence[StrPath], cwd: str | None = None, extra_environ: Mapping[str, str] | None = None) -> None:
        env = os.environ.copy()
        if extra_environ:
            env.update(extra_environ)
        _ctx.run_subprocess(cmd, cwd, env)

    with (
        _bootstrap_build_env(
            isolation,
            srcdir,
            'wheel',
            config_settings,
            skip_dependency_check,
            dependency_constraints_txt,
            installer,
            env_dir,
            runner=run_subprocess,
        ) as builder,
        tempfile.TemporaryDirectory() as tempdir,
        open(
            os.path.join(builder.metadata_path(tempdir, config_settings), 'METADATA'),
            'rb',
        ) as metadata_file,
    ):
        _print_metadata(metadata_file.read())

    return []


def _wheel_metadata(wheel: StrPath) -> bytes:
    with zipfile.ZipFile(wheel) as archive:
        names = [name for name in archive.namelist() if name.count('/') == 1 and name.endswith('.dist-info/METADATA')]
        if len(names) != 1:
            msg = f'{os.fspath(wheel)!r} is not a valid wheel: expected one .dist-info/METADATA, found {len(names)}'
            raise BuildException(msg)
        return archive.read(names[0])


def _print_metadata(raw_metadata: bytes) -> None:
    import packaging.metadata

    valid_metadata, _ = packaging.metadata.parse_email(raw_metadata)
    print(  # noqa: T201
        json.dumps(valid_metadata, ensure_ascii=False, indent=2),
    )


def main_parser() -> argparse.ArgumentParser:
    """
    Construct the main parser.
    """

    class NegativeCountAction(argparse.Action):
        def __init__(
            self,
            option_strings: Sequence[str],
            dest: str,
            default: int | None = None,
            help: str | None = None,
        ) -> None:
            super().__init__(
                option_strings=option_strings,
                dest=dest,
                nargs=0,
                default=default,
                help=help,
            )

        def __call__(
            self,
            parser: argparse.ArgumentParser,  # noqa: ARG002
            namespace: argparse.Namespace,
            values: str | Sequence[str] | None,  # noqa: ARG002
            option_string: str | None = None,  # noqa: ARG002
        ) -> None:
            setattr(namespace, self.dest, getattr(namespace, self.dest, 0) - 1)

    make_parser = partial(
        argparse.ArgumentParser,
        add_help=False,
        description="""\
    A simple, correct Python build frontend.

    By default, a source distribution (sdist) is built from the project root
    and a binary distribution (wheel) is built from the sdist.
    If this is undesirable, you can pass `--sdist` and/or `--wheel`
    to build distributions independently of each other.
    """.rstrip(),
        # Prevent argparse from taking up the entire width of the terminal window
        # which impedes readability. Also keep the description formatted.
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    if sys.version_info >= (3, 14):  # pragma: no branch
        make_parser = partial(make_parser, suggest_on_error=True)  # pragma: no cover

    parser = make_parser()
    parser.add_argument(
        'srcdir',
        type=str,
        nargs='?',
        default=os.getcwd(),
        help='source directory, .tar.gz source distribution, or (with --metadata) a .whl to read metadata from '
        '(defaults to the current working directory)',
    )

    global_group = parser.add_argument_group('global options')
    global_group.add_argument(
        '-h',
        '--help',
        action='help',
        default=argparse.SUPPRESS,
        help='show this help message and exit',
    )
    global_group.add_argument(
        '--version',
        '-V',
        action='version',
        version=f'build {build.__version__} ({",".join(build.__path__)})',
    )
    verbosity_exclusive_group = global_group.add_mutually_exclusive_group()
    verbosity_exclusive_group.add_argument(
        '--quiet',
        '-q',
        dest='verbosity',
        action=NegativeCountAction,
        default=0,
        help='reduce verbosity',
    )
    verbosity_exclusive_group.add_argument(
        '--verbose',
        '-v',
        dest='verbosity',
        action='count',
        default=0,
        help='increase verbosity',
    )

    build_group = parser.add_argument_group('build options')
    build_group.add_argument(
        '--outdir',
        '-o',
        help=f'output directory (defaults to {{srcdir}}{os.sep}dist).  Cannot be used together with ``--metadata``',
        metavar='PATH',
    )
    build_group.add_argument(
        '--sdist-extract-dir',
        help='extract the intermediate sdist to PATH (created if missing and kept afterwards) instead of a random '
        'temporary directory; reusing it across rebuilds gives compiler caches such as ccache/sccache a stable '
        'source path. Only affects the default (via-sdist) build and building a wheel from an sdist',
        metavar='PATH',
    )
    build_group.add_argument(
        '--sdist',
        '-s',
        dest='distributions',
        action='append_const',
        const='sdist',
        help='build a source distribution (disables the default behavior)',
    )
    build_group.add_argument(
        '--wheel',
        '-w',
        dest='distributions',
        action='append_const',
        const='wheel',
        help='build a wheel (disables the default behavior)',
    )
    build_group.add_argument(
        '--metadata',
        action='store_true',
        help="print out a wheel's metadata in JSON format, building it first unless the source argument is already a "
        '.whl. Cannot be used in conjunction with ``--sdist`` or ``--wheel``',
    )
    build_group.add_argument(
        '--report',
        help='write a machine-readable JSON report of the built artifacts (name, path, kind, size and SHA-256 hash) '
        'to this path. Cannot be used together with ``--metadata``',
        metavar='PATH',
    )
    build_group.add_argument(
        '--config-setting',
        '-C',
        dest='config_settings',
        action='append',
        help='settings to pass to the backend.  Multiple settings can be provided. '
        'Settings beginning with a hyphen will erroneously be interpreted as options to build if separated '
        'by a space; use ``--config-setting=--my-setting -C--my-other-setting`` instead. '
        'A setting passed without ``=VALUE`` is given an empty value, but this form is not supported by pip; '
        'write ``KEY=`` instead for compatibility',
        metavar='KEY=[VALUE]',
    )
    build_group.add_argument(
        '--config-json',
        help='settings to pass to the backend as a JSON object. '
        'This is an alternative to ``--config-setting`` that allows complex nested structures. '
        'Cannot be used together with ``--config-setting`` unless ``--layered-config`` is passed, '
        'which merges the JSON object as the baseline layer with the CLI settings as the highest-priority layer',
        metavar='JSON_STRING',
    )
    build_group.add_argument(
        '--layered-config',
        dest='layered_config',
        action='store_true',
        default=False,
        help='enable the layered configuration plan when combining ``--config-json`` (shared baseline) '
        'with ``--config-setting`` (per-target CLI settings). List values for the same key are appended '
        'in layer and command-line order by default; plain single values are overridden by the higher-priority '
        'layer. Use ``--config-merge-policy`` to declare append or replace per repeatable key. Without this flag '
        '``--config-json`` and ``--config-setting`` keep their original mutually exclusive behavior',
    )
    build_group.add_argument(
        '--config-merge-policy',
        dest='config_merge_policies',
        action='append',
        metavar='KEY=append|replace',
        help='merge policy for a key in a layered configuration plan. ``append`` concatenates the lower-layer '
        'list with the higher-layer values (the default when both layers provide lists); ``replace`` lets the '
        'higher-priority value win even when the baseline is a list. May be passed multiple times',
    )

    install_group = parser.add_argument_group('installation options')
    env_exclusive_group = install_group.add_mutually_exclusive_group()
    env_exclusive_group.add_argument(
        '--installer',
        choices=_env.INSTALLERS,
        default='pip',
        help='Python package installer to use (defaults to pip)',
    )
    env_exclusive_group.add_argument(
        '--no-isolation',
        '-n',
        action='store_true',
        help='disable building the project in an isolated virtual environment. '
        'Build dependencies must be installed separately when this option is used',
    )
    install_group.add_argument(
        '--env-dir',
        help='create the isolated build environment at this location instead of a temporary directory. The location '
        'must be empty; it is removed on success and kept on failure so it can be inspected',
        metavar='PATH',
    )
    install_group.add_argument(
        '--dependency-constraints-txt',
        help='constrain build dependencies using a constraints.txt when installing dependencies',
        metavar='PATH',
    )
    install_group.add_argument(
        '--skip-dependency-check',
        '-x',
        action='store_true',
        help='do not check that build dependencies are installed',
    )

    return parser


def _parse_config_settings(raw_config_settings: list[str]) -> dict[str, str | list[str]]:
    config_settings = dict[str, str | list[str]]()

    for arg in raw_config_settings:
        setting, sep, value = arg.partition('=')
        if not sep:
            warnings.warn(
                f'Config setting {setting!r} was passed without a value; this form is not supported by pip. '
                f'Write {setting}= instead to be compatible with both tools',
                stacklevel=2,
            )
        existing = config_settings.get(setting)
        if existing is None:
            config_settings[setting] = value
        elif isinstance(existing, list):
            existing.append(value)
        else:
            config_settings[setting] = [existing, value]

    return config_settings


CONFIG_MERGE_APPEND = 'append'
CONFIG_MERGE_REPLACE = 'replace'
_CONFIG_MERGE_POLICIES: frozenset[str] = frozenset({CONFIG_MERGE_APPEND, CONFIG_MERGE_REPLACE})

_CONFIG_LAYER_JSON = 'config-json'
_CONFIG_LAYER_CLI = 'config-setting'


class _ConfigLayer(NamedTuple):
    """One ordered source layer of backend config settings (lowest priority first)."""

    source: str
    settings: Mapping[str, JSONValue]


class ConfigPlan:
    """
    A resolved layered configuration snapshot.

    The merged mapping is built from deep copies of every source layer, so mutating
    the decoded JSON object or the caller's layer mappings after the plan is built
    cannot change this plan. The same snapshot is passed to the dependency query
    and to the backend build call for one invocation.
    """

    def __init__(
        self,
        settings: Mapping[str, JSONValue],
        *,
        layers: Sequence[_ConfigLayer],
        policies: Mapping[str, str] | None = None,
    ) -> None:
        self._settings: dict[str, JSONValue] = copy.deepcopy(dict(settings))
        self.layers: tuple[_ConfigLayer, ...] = tuple(layers)
        self.policies: dict[str, str] = dict(policies or {})

    @property
    def settings(self) -> Mapping[str, JSONValue]:
        """The merged settings with a read-only outer mapping."""
        return MappingProxyType(self._settings)

    def as_dict(self) -> dict[str, JSONValue]:
        """Return an independent plain-dict copy of the merged settings."""
        return copy.deepcopy(self._settings)

    def __eq__(self, other: object) -> bool:
        if isinstance(other, ConfigPlan):
            return self._settings == other._settings
        if isinstance(other, Mapping):
            return self._settings == dict(other)
        return NotImplemented

    def __repr__(self) -> str:
        sources = [layer.source for layer in self.layers]
        return f'ConfigPlan({self._settings!r}, layers={sources!r})'


def _parse_config_merge_policies(raw: Sequence[str] | Mapping[str, str] | None) -> dict[str, str]:
    """Parse ``KEY=append|replace`` policy declarations into a key-to-policy mapping."""
    if raw is None:
        return {}
    if isinstance(raw, Mapping):
        policies = dict(raw)
    else:
        policies = {}
        for item in raw:
            key, separator, policy = item.partition('=')
            if not separator or not key or policy not in _CONFIG_MERGE_POLICIES:
                msg = (
                    f'Invalid config merge policy {item!r}: expected KEY={CONFIG_MERGE_APPEND} or '
                    f'KEY={CONFIG_MERGE_REPLACE} (for example "--config-merge-policy=list={CONFIG_MERGE_APPEND}")'
                )
                raise ConfigSettingsMergeError(msg, key=key or item)
            policies[key] = policy
    for key, policy in policies.items():
        if policy not in _CONFIG_MERGE_POLICIES:
            msg = (
                f'Invalid merge policy for config setting {key!r}: {policy!r}; '
                f'expected {CONFIG_MERGE_APPEND!r} or {CONFIG_MERGE_REPLACE!r}'
            )
            raise ConfigSettingsMergeError(msg, key=key)
    return policies


def _build_config_layers(
    config_json: str | Mapping[str, JSONValue] | None,
    config_settings: Sequence[str] | Mapping[str, JSONValue] | None,
    merge_policies: Sequence[str] | Mapping[str, str] | None = None,
) -> tuple[list[_ConfigLayer], dict[str, str]]:
    """Build the ordered low-to-high priority layers from the JSON baseline and CLI args."""
    layers: list[_ConfigLayer] = []

    if config_json:
        if isinstance(config_json, str):
            try:
                json_settings = json.loads(config_json)
            except json.JSONDecodeError as exc:
                raise ConfigSettingsMergeError(f'Invalid JSON in --config-json: {exc}') from exc
            if not isinstance(json_settings, dict):
                msg = '--config-json must contain a JSON object (dict), not a list or primitive value'
                raise ConfigSettingsMergeError(msg)
        elif isinstance(config_json, Mapping):
            json_settings = dict(config_json)
        else:
            msg = '--config-json must be a JSON object string or a mapping'
            raise ConfigSettingsMergeError(msg)
        layers.append(_ConfigLayer(_CONFIG_LAYER_JSON, json_settings))

    if config_settings:
        if isinstance(config_settings, Mapping):
            cli_settings: Mapping[str, JSONValue] = dict(config_settings)
        else:
            cli_settings = _parse_config_settings(list(config_settings))
        layers.append(_ConfigLayer(_CONFIG_LAYER_CLI, cli_settings))

    return layers, _parse_config_merge_policies(merge_policies)


def _value_shape_description(value: JSONValue) -> str:
    if value is None:
        return 'null'
    if isinstance(value, list):
        return f'a list of {len(value)} item(s)'
    if isinstance(value, dict):
        return f'an object with {len(value)} key(s)'
    return f'a {type(value).__name__} scalar'


def _merge_config_value(
    key: str,
    current: JSONValue,
    incoming: JSONValue,
    *,
    current_layer: str,
    incoming_layer: str,
    policy: str | None,
) -> JSONValue:
    """Merge one key between two layers according to its policy."""
    if policy == CONFIG_MERGE_REPLACE:
        return copy.deepcopy(incoming)

    current_is_list = isinstance(current, list)
    incoming_is_list = isinstance(incoming, list)

    if policy == CONFIG_MERGE_APPEND:
        current_items = current if current_is_list else [current]
        incoming_items = incoming if incoming_is_list else [incoming]
        return [*copy.deepcopy(current_items), *copy.deepcopy(incoming_items)]

    if current_is_list and incoming_is_list:
        # Repeatable settings accumulate in layer order and, within a layer,
        # in command-line occurrence order (c before d).
        return [*copy.deepcopy(current), *copy.deepcopy(incoming)]

    if current_is_list != incoming_is_list:
        msg = (
            f'Config setting {key!r} has incompatible shapes across layers: layer {current_layer!r} provides '
            f'{_value_shape_description(current)} {current!r} but layer {incoming_layer!r} provides '
            f'{_value_shape_description(incoming)} {incoming!r}. The layered plan cannot tell whether the list '
            f'should be extended or replaced; declare "--config-merge-policy={key}={CONFIG_MERGE_APPEND}" to '
            f'combine repeatable values or "--config-merge-policy={key}={CONFIG_MERGE_REPLACE}" to let layer '
            f'{incoming_layer!r} win'
        )
        raise ConfigSettingsMergeError(msg, key=key, layers=(current_layer, incoming_layer))

    # Ordinary single values follow priority: the higher-priority layer wins.
    return copy.deepcopy(incoming)


def _merge_config_layers(
    layers: Sequence[_ConfigLayer],
    policies: Mapping[str, str] | None = None,
) -> dict[str, JSONValue]:
    """Merge ordered layers into one independent snapshot dict."""
    resolved_policies = policies or {}
    merged: dict[str, JSONValue] = {}
    winning_layer: dict[str, str] = {}

    for layer in layers:
        for key, incoming in layer.settings.items():
            if key not in merged:
                merged[key] = copy.deepcopy(incoming)
                winning_layer[key] = layer.source
                continue
            merged[key] = _merge_config_value(
                key,
                merged[key],
                incoming,
                current_layer=winning_layer[key],
                incoming_layer=layer.source,
                policy=resolved_policies.get(key),
            )
            winning_layer[key] = layer.source

    return merged


def build_config_plan(
    *,
    config_json: str | Mapping[str, JSONValue] | None = None,
    config_settings: Sequence[str] | Mapping[str, JSONValue] | None = None,
    merge_policies: Sequence[str] | Mapping[str, str] | None = None,
) -> ConfigPlan:
    """
    Build the explicit layered configuration plan for one invocation.

    ``config_json`` is the shared JSON backend-config baseline (typed JSON values
    are preserved, including ``null``); ``config_settings`` is the per-target CLI
    layer (raw ``KEY=VALUE`` arguments or an already-parsed mapping). The returned
    :class:`ConfigPlan` is a deep-copied snapshot that both the dependency query and
    the build should use.
    """
    layers, policies = _build_config_layers(config_json, config_settings, merge_policies)
    return ConfigPlan(_merge_config_layers(layers, policies), layers=layers, policies=policies)


def main(cli_args: Sequence[str], prog: str | None = None) -> None:
    """
    Parse the CLI arguments and invoke the build process.

    :param cli_args: CLI arguments
    :param prog: Program name to show in help text
    """
    parser = main_parser()
    if prog:
        parser.prog = prog
    args = parser.parse_args(cli_args, _CliArgs())

    if args.env_dir is not None and args.no_isolation:
        parser.error('--env-dir: not allowed with --no-isolation')

    if args.config_json is not None and args.config_settings and not args.layered_config:
        parser.error(
            'argument --config-json: not allowed with argument -C/--config-setting; '
            'pass --layered-config to merge the JSON baseline with the CLI settings as a layered plan'
        )

    _setup_cli(verbosity=args.verbosity)

    is_file = os.path.isfile(args.srcdir)
    sdist_input = is_file and os.fspath(args.srcdir).lower().endswith('.tar.gz')
    wheel_input = is_file and os.fspath(args.srcdir).lower().endswith('.whl')
    run_build = partial(
        _select_build(parser, args, sdist_input=sdist_input, wheel_input=wheel_input),
        config_settings=_resolve_config_settings(args),
        isolation=not args.no_isolation,
        skip_dependency_check=args.skip_dependency_check,
        dependency_constraints_txt=args.dependency_constraints_txt,
        installer=args.installer,
        env_dir=args.env_dir,
    )

    if args.outdir is not None:
        outdir = args.outdir
    elif sdist_input or wheel_input:
        outdir = os.path.dirname(os.path.abspath(args.srcdir))
    else:
        outdir = os.path.join(args.srcdir, 'dist')

    with _handle_build_error(env_dir=args.env_dir, sdist_extract_dir=args.sdist_extract_dir, isolation=not args.no_isolation):
        if sdist_input:
            with _extract_sdist(args.srcdir, extract_dir=args.sdist_extract_dir) as extracted_srcdir:
                built = run_build(extracted_srcdir, outdir)
        else:
            built = run_build(args.srcdir, outdir)
        if args.report is not None:
            _write_report(args.report, outdir, built)
        if _ctx.verbosity >= -1 and built:
            artifact_list = _natural_language_list(
                ['{underline}{}{reset}{bold}{green}'.format(artifact, **_styles.get()['stdout']) for artifact in built]
            )
            _cprint('{bold}{green}Successfully built {}{reset}', artifact_list)


class _ArtifactReport(TypedDict):
    name: str
    path: str
    kind: str
    size: int
    hashes: dict[str, str]


class _BuildReport(TypedDict):
    version: str
    artifacts: list[_ArtifactReport]


def _write_report(path: StrPath, outdir: StrPath, artifacts: Sequence[str]) -> None:
    report: _BuildReport = {
        'version': '1.0',
        'artifacts': [_describe_artifact(os.path.abspath(os.path.join(outdir, name)), name) for name in artifacts],
    }
    data = json.dumps(report, indent=2) + '\n'

    report_dir = os.path.dirname(os.path.abspath(path))
    os.makedirs(report_dir, exist_ok=True)
    # A file made by mkstemp has mode 0600; a file in a temporary directory obeys the umask.
    with tempfile.TemporaryDirectory(dir=report_dir) as tmp_dir:
        tmp = os.path.join(tmp_dir, os.path.basename(path))
        with open(tmp, 'w', encoding='utf-8') as report_file:
            report_file.write(data)
        os.replace(tmp, path)


def _describe_artifact(path: str, name: str) -> _ArtifactReport:
    digest = hashlib.sha256()
    size = 0
    with open(path, 'rb') as artifact:
        while chunk := artifact.read(65536):
            size += len(chunk)
            digest.update(chunk)
    return {
        'name': name,
        'path': path,
        'kind': 'sdist' if name.endswith('.tar.gz') else 'wheel',
        'size': size,
        'hashes': {'sha256': digest.hexdigest()},
    }


def _resolve_config_settings(args: _CliArgs) -> Mapping[str, JSONValue]:
    config_json = getattr(args, 'config_json', None)
    config_settings = getattr(args, 'config_settings', None)
    merge_policies = getattr(args, 'config_merge_policies', None)
    layered_enabled = bool(getattr(args, 'layered_config', False))

    has_json = bool(config_json)
    has_cli = bool(config_settings)

    if not has_json and not has_cli:
        return {}

    # A single source keeps the original resolution stage unchanged. A combined
    # invocation is the explicit layered plan (the CLI requires --layered-config
    # to reach this path; direct callers supply both layers themselves).
    if not has_json or not has_cli or layered_enabled:
        try:
            layers, policies = _build_config_layers(config_json, config_settings, merge_policies)
        except ConfigSettingsMergeError as exc:
            _error(str(exc))
        if len(layers) == 1 and not policies:
            return layers[0].settings
        return _merge_config_layers(layers, policies)

    try:
        layers, policies = _build_config_layers(config_json, config_settings, merge_policies)
        return _merge_config_layers(layers, policies)
    except ConfigSettingsMergeError as exc:
        _error(str(exc))


def _select_build(
    parser: argparse.ArgumentParser, args: _CliArgs, *, sdist_input: bool, wheel_input: bool
) -> partial[list[str]]:
    if args.report is not None and args.metadata:
        parser.error('--report: not allowed with --metadata')
    if args.outdir is not None and args.metadata:
        parser.error('--outdir: not allowed with --metadata')
    if wheel_input and not args.metadata:
        parser.error('a wheel can only be used with --metadata, to read its metadata; it cannot be built from')
    if args.metadata and args.distributions:
        parser.error('--metadata: not allowed with --sdist or --wheel')
    if sdist_input and args.distributions and 'sdist' in args.distributions:
        parser.error(
            'cannot build a source distribution from a source distribution; '
            'pass --wheel to build a wheel from the sdist (see https://github.com/pypa/build/issues/311)'
        )
    if args.metadata:
        return partial(_build_metadata, distributions=['wheel'])
    if sdist_input:
        distributions: list[Distribution] = args.distributions or ['wheel']
        return partial(build_package, distributions=distributions)
    if args.distributions:
        return partial(build_package, distributions=args.distributions)
    return partial(build_package_via_sdist, distributions=['wheel'], sdist_extract_dir=args.sdist_extract_dir)


@contextlib.contextmanager
def _prepare_sdist_archive(archive_path: StrPath, *, extract_dir: StrPath) -> Generator[tuple[Callable[[StrPath], None], str]]:

    name = os.path.basename(os.fspath(archive_path))
    try:
        parse_sdist_filename(name)
    except (InvalidSdistFilename, InvalidVersion) as exc:
        msg = f'{name!r} does not look like a source distribution: {exc}'
        raise BuildException(msg) from exc

    extract_dir = os.fspath(extract_dir)

    with tarfile.open(archive_path) as archive:
        safe_members = [tarfile.data_filter(m, extract_dir) for m in archive.getmembers()]

        # Remove redundant dots for validation only; do not collapse '..' across symlinks.
        normalized_members = [(PurePosixPath(m.name).as_posix(), m) for m in safe_members]
        top_level_dirs = {name.split('/', 1)[0] for name, _ in normalized_members if name != '.'}
        try:
            (top_level_dir,) = top_level_dirs
        except ValueError:
            msg = (
                f'source distribution {archive_path} must contain a single top-level directory, got: {sorted(top_level_dirs)}'
            )
            raise BuildException(msg) from None

        if not any(name == f'{top_level_dir}/PKG-INFO' and member.isfile() for name, member in normalized_members):
            msg = (
                f'source distribution {archive_path} does not contain {top_level_dir}/PKG-INFO; '
                'this does not appear to be a valid source distribution'
            )
            raise BuildException(msg)

        yield (
            partial(
                archive.extractall,
                # We filtered the member list further up so we don't need to do it again.
                filter='fully_trusted',
                members=safe_members,
            ),
            top_level_dir,
        )


@contextlib.contextmanager
def _extract_sdist(archive_path: StrPath, *, extract_dir: StrPath | None = None) -> Generator[str]:

    if extract_dir is None:
        extract_dir = tempfile.mkdtemp(prefix='build-via-sdist-')
        try:
            with _prepare_sdist_archive(archive_path, extract_dir=extract_dir) as (extractall, top_level_dir):
                extractall(extract_dir)
            sdist_dir = os.path.join(extract_dir, top_level_dir)
            yield sdist_dir
        finally:
            shutil.rmtree(extract_dir, ignore_errors=True)

    else:
        if os.path.exists(extract_dir) and not os.path.isdir(extract_dir):
            msg = f'Sdist extract location is not a directory: {extract_dir}'
            raise BuildException(msg)
        os.makedirs(extract_dir, exist_ok=True)

        with _prepare_sdist_archive(archive_path, extract_dir=extract_dir) as (extractall, top_level_dir):
            sdist_dir = os.path.join(extract_dir, top_level_dir)
            if os.path.lexists(sdist_dir):
                shutil.rmtree(sdist_dir)
            # Fails if another account recreated the tree since, and keeps it from adding files while the backend runs.
            os.mkdir(sdist_dir, 0o700)
            extractall(extract_dir)

        yield sdist_dir


def entrypoint() -> None:
    main(sys.argv[1:])


if __name__ == '__main__':  # pragma: no cover
    main(sys.argv[1:], 'python -m build')


__all__ = [
    'main',
    'main_parser',
]
