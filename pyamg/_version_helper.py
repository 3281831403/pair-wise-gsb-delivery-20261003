"""Print a package version without requiring readable git tags.

The normal build derives its version from versioningit, which needs a git
tag.  Some build environments mount the repository read-only and expose no
tags; in that case a static development version keeps the native build
self-contained.
"""

import versioningit


def main():
    try:
        print(versioningit.get_version('.'))
    except Exception:
        print('5.4.2.dev0')


if __name__ == '__main__':
    main()
