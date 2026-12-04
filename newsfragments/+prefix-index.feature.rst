Reuse a single prefix index across ``iterdir`` and ``glob`` calls so
that listing or searching one directory no longer rescans the whole
archive namelist. The index updates incrementally when an appendable
archive gains members, leaving unrelated subtrees untouched while
preserving the existing ordering and lookup semantics.
