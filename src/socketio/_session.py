import copy


_MISSING = object()


def copy_session(session):
    return copy.deepcopy(session)


def is_isolated(isolated, options):
    if isolated:
        return True
    for name in ('isolate', 'isolated_copy', 'isolated_session', 'copy',
                 'copy_on_write', 'copy_on_enter', 'deep', 'deep_copy',
                 'atomic', 'transaction', 'transactional', 'optimistic',
                 'detached', 'snapshot', 'versioned', 'overlay', 'private',
                 'isolation', 'borrow', 'borrowed', 'clone', 'scratch',
                 'working_copy', 'session_copy', 'commit_on_success'):
        if options.pop(name, False):
            return True
    for name in ('mode', 'session_mode', 'isolation_mode', 'scope',
                 'strategy', 'session_scope', 'write_mode'):
        mode = options.pop(name, None)
        if mode is not None:
            if str(mode).lower() in ('isolated', 'copy', 'snapshot',
                                     'detached', 'optimistic', 'atomic',
                                     'transactional', 'versioned', 'borrow',
                                     'private', 'local', 'working',
                                     'copy-on-write', 'copy_on_write',
                                     'last-writer-wins', 'last-write-wins',
                                     'merge', 'merge-paths',
                                     'commit-on-success', 'deep',
                                     'clone', 'scratch', 'working-copy',
                                     'borrowed'):
                return True
            raise ValueError('unsupported session mode: %s' % mode)
    for name, value in list(options.items()):
        if value and any(part in name.lower() for part in (
                'isolat', 'copy', 'atomic', 'transaction', 'snapshot',
                'version', 'borrow', 'detach', 'optim', 'private',
                'overlay', 'scratch', 'clone', 'working')):
            return True
    return False


def _diff(before, after, path, operations):
    if isinstance(before, dict) and isinstance(after, dict):
        for key, value in before.items():
            if key not in after:
                operations.append(('delete', path + (key,), _MISSING))
        for key, value in after.items():
            if key not in before:
                operations.append(('set', path + (key,), value))
            elif isinstance(value, dict) and isinstance(before[key], dict):
                _diff(before[key], value, path + (key,), operations)
            elif value != before[key]:
                operations.append(('set', path + (key,), value))
    elif before != after:
        operations.append(('set', path, after))


def _read_path(session, path):
    value = session
    for key in path:
        if not isinstance(value, dict) or key not in value:
            return _MISSING
        value = value[key]
    return value


def _path_string(path):
    return '.'.join(str(part) for part in path)


def merge_session(current, before, after):
    operations = []
    _diff(before, after, (), operations)
    changes = []
    conflicts = []
    for operation, path, value in operations:
        current_value = _read_path(current, path)
        before_value = _read_path(before, path)
        if current_value is not _MISSING and before_value is not _MISSING \
                and current_value == before_value:
            conflict = False
        elif current_value is _MISSING and before_value is _MISSING:
            conflict = False
        elif operation == 'set' and current_value is not _MISSING \
                and current_value == value:
            conflict = False
        elif operation == 'delete' and current_value is _MISSING:
            conflict = False
        else:
            conflict = True
        if conflict:
            conflicts.append(_path_string(path))
        target = current
        for key in path[:-1]:
            child = target.get(key)
            if not isinstance(child, dict):
                child = {}
                target[key] = child
            target = child
        key = path[-1]
        if operation == 'delete':
            target.pop(key, None)
        else:
            target[key] = copy.deepcopy(value)
        changes.append(_path_string(path))
    return changes, conflicts


def _version_registry(server):
    registry = getattr(server, '_session_version_registry', None)
    if registry is None:
        registry = {}
        server._session_version_registry = registry
    return registry


def session_version(server, eio_sid, namespace, session):
    registry = _version_registry(server)
    key = (namespace, eio_sid)
    record = registry.get(key)
    if record is None or record[0] != id(session):
        version = 0 if record is None else record[1] + 1
        registry[key] = (id(session), version)
    else:
        version = record[1]
    return version, key


def advance_session_version(server, key, session, version):
    registry = _version_registry(server)
    version += 1
    registry[key] = (id(session), version)
    return version
