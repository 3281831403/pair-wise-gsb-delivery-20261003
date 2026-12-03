Advanced usage
===============

Packer
------

autoreset
~~~~~~~~~

When you used ``autoreset=False`` option of :class:`~msgpack.Packer`, 
``pack()`` method doesn't return packed ``bytes``.

You can use :meth:`~msgpack.Packer.bytes` or :meth:`~msgpack.Packer.getbuffer` to
get packed data.

``bytes()`` returns ``bytes`` object.  ``getbuffer()`` returns some bytes-like
object.  It's concrete type is implement detail and it will be changed in future
versions.

You can reduce temporary bytes object by using ``Unpacker.getbuffer()``.

.. code-block:: python

    packer = Packer(use_bin_type=True, autoreset=False)

    packer.pack([1, 2])
    packer.pack([3, 4])

    with open('data.bin', 'wb') as f:
        f.write(packer.getbuffer())

    packer.reset()  # reset internal buffer

Deterministic manifest fingerprints
-----------------------------------

MessagePack maps are unordered, and a Python ``dict`` silently drops keys that
occur more than once.  That makes raw ``packb()`` output unsuitable as a
stable fingerprint for an archived manifest.  The :mod:`msgpack.fingerprint`
module adds a separate verification entry point that decodes the manifest
without rebuilding it through ``dict`` and emits canonical bytes plus a digest.

Each map is decoded into an :class:`~msgpack.fingerprint.OrderedMap`: an
ordered list of ``(key, value)`` pairs in stream order.  Repeated keys are
retained, and a text key (``str``) stays distinct from a binary key
(``bytes``) that has the same surface value, such as ``"k"`` and ``b"k"``.

.. code-block:: python

    from msgpack import Packer
    from msgpack.fingerprint import canonical_fingerprint

    packer = Packer()
    node_a = packer.pack_map_pairs([("k", 1), (b"k", 2)])
    node_b = packer.pack_map_pairs([(b"k", 2), ("k", 1)])
    assert node_a != node_b
    assert canonical_fingerprint(node_a) == canonical_fingerprint(node_b)

Three modes control how map entries are ordered.  Arrays are never reordered
(their position is meaningful), and extension types, timestamps and binary
payloads keep their original type, code and byte length.  The same rules are
applied recursively to every nested map.

* ``mode="canonical"`` (the default) sorts keys into one total order, with
  every text key before every binary key.  It is only valid when each typed
  key occurs once; a repeated key raises
  :class:`~msgpack.exceptions.DuplicateMapKey` because reordering entries
  whose relative order may carry business meaning would be ambiguous.
* ``mode="pairs"`` keeps every entry and uses a stable sort, so repeated keys
  stay adjacent and preserve their original relative order.  Two manifests can
  be checked pair by pair; manifests whose repeated values appear in a
  different order intentionally produce different bytes.
* ``mode="preserve"`` does not reorder any map.  Entries are emitted in the
  exact stream order, so output only matches when the inputs were already
  equivalent apart from nested canonicalization.

.. code-block:: python

    from msgpack.exceptions import DuplicateMapKey
    from msgpack.fingerprint import MODE_PAIRS, MODE_PRESERVE, canonical_bytes

    duplicated = packer.pack_map_pairs([("k", 1), ("k", 9), (b"k", 2)])

    try:
        canonical_bytes(duplicated)  # default canonical mode
    except DuplicateMapKey:
        pass  # order of the repeated "k" entries is not safe to canonicalize

    canonical_bytes(duplicated, mode=MODE_PAIRS)     # pair-by-pair check
    canonical_bytes(duplicated, mode=MODE_PRESERVE)  # exact stream order
