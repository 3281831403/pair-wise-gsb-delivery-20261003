---
title: Mirroring
---

The [`mirroring`][mirroring] plugin enables replicating uploads and deletes to
other storages. This can be useful for setting up a backup storage, or when
migrating files from one storage to another.

```rb
Shrine.plugin :mirroring, mirror: { store: :other_store }
```

With the above setup, any upload and delete to `:store` will be replicated to
`:other_store`.

```rb
file = Shrine.upload(io, :store) # uploads to :store and :other_store
file.delete                      # deletes from :store and :other_store
```

You can skip mirroring for a specific upload/delete call by passing `mirror:
false`:

```rb
file = Shrine.upload(io, :store, mirror: false) # skips mirroring
file.delete(mirror: false)                      # skips mirroring
```

## Multiple storages

You can mirror to multiple storages by specifying an array:

```rb
Shrine.plugin :mirroring, mirror: {
  store: [:other_store_1, :other_store_2]
}
```

## Backup storage

If you want the mirror storage to act as a backup, you can disable mirroring
deletes:

```rb
Shrine.plugin :mirroring, mirror: { ... }, delete: false
```

## Backgrounding

You can have mirroring performed in a background job:

```rb
Shrine.mirror_upload_block do |file, **options|
  MirrorUploadJob.perform_async(file.shrine_class.name, file.data)
end

Shrine.mirror_delete_block do |file|
  MirrorDeleteJob.perform_async(file.shrine_class.name, file.data)
end
```
```rb
class MirrorUploadJob
  include Sidekiq::Worker

  def perform(shrine_class, file_data)
    shrine_class = Object.const_get(shrine_class)

    file = shrine_class.uploaded_file(file_data)
    file.mirror_upload
  end
end
```
```rb
class MirrorDeleteJob
  include Sidekiq::Worker

  def perform(shrine_class, file_data)
    shrine_class = Object.const_get(shrine_class)

    file = shrine_class.uploaded_file(file_data)
    file.mirror_delete
  end
end
```

## API

You can disable automatic mirroring and perform mirroring manually:

```rb
# disable automatic mirroring of uploads and deletes
Shrine.plugin :mirroring, mirror: { ... }, upload: false, delete: false
```

To perform mirroring, you can call `UploadedFile#mirror_upload` and
`UploadedFile#mirror_delete`:

```rb
file = Shrine.upload(io, :store) # upload to :store
file.mirror_upload               # upload to :other_store

file.delete                      # delete from :store
file.mirror_delete               # delete from :other_store
```

If you've set up backgrounding, you can use
`UploadedFile#mirror_upload_background` and
`UploadedFile#mirror_delete_background` to call the background block instead:

```rb
file = Shrine.upload(io, :store) # upload to :store
file.mirror_upload_background    # spawn mirror upload background job

file.delete                      # delete from :store
file.mirror_delete_background    # spawn mirror delete background job
```

## Restorable mirroring

Regular mirroring writes every mirror synchronously and, if a mirror is
unavailable, the write to that mirror is lost. Restorable mirroring keeps
track of which mirrors have received a confirmed write for the current
*generation* of the main object, and gives you explicit information about the
mirrors that still need to be written. This makes it possible to retry failed
mirror writes from a background job without ever overwriting a newer
generation that may have replaced the main object in the meantime.

```rb
Shrine.plugin :mirroring,
  mirror:     { store: [:mirror_a, :mirror_b] },
  restorable: true
```

Each generation is identified by a SHA-256 digest of its content, stored on
the main object's metadata under the `mirror_digest` key.

### Mirroring information

`UploadedFile#mirroring_info` returns a serializable hash describing the
generation and the mirrors that are still pending:

```rb
file = Shrine.upload(io, :store, mirror: false)

file.mirroring_info
#=> {
#     "file"              => { "id" => "...", "storage" => "store", "metadata" => {...} },
#     "mirror_digest"     => "ed7002b439e9ac845f22357d822bac14...",
#     "pending_mirrors"   => ["mirror_a", "mirror_b"],
#     "confirmed_mirrors" => [],
#   }
```

When a mirror block is registered in restorable mode, it receives the
mirroring information as the second argument:

```rb
Shrine.mirror_upload_block do |file, mirroring_info, **options|
  MirrorUploadJob.perform_async(file.shrine_class.name, mirroring_info)
end
```

### Restoring pending mirrors

`UploadedFile#mirror_restore` writes only the mirrors listed as pending. Before
reading the main object it verifies that the content still matches the
generation captured in the mirroring information. If another confirmed upload
has replaced the main object in the meantime, a `Shrine::MirrorChanged`
exception is raised and no mirror is touched, so a stale job can never splice
two generations together or mark a generation it didn't write as restored.

```rb
class MirrorUploadJob
  include Sidekiq::Worker

  def perform(shrine_class_name, mirroring_info)
    shrine_class = Object.const_get(shrine_class_name)
    file         = shrine_class.uploaded_file(mirroring_info["file"])

    file.mirror_restore(mirroring_info)
  rescue Shrine::MirrorChanged
    # the main object was replaced by a newer generation; skip this job
  end
end
```

Only the pending mirrors are uploaded; mirrors already confirmed for the
generation are skipped, so retries don't re-upload healthy replicas or the
main object.

### Sequential streams

An input can be a sequential stream that cannot be rewound. Restorable
mirroring buffers such a stream into a temporary file while the main object is
written, and every mirror then reads the full buffered content. A mirror
consuming the input therefore can never cause a later mirror to receive fewer
bytes. The original stream is still closed exactly once, preserving Shrine's
existing closing contract.

[mirroring]: https://github.com/shrinerb/shrine/blob/master/lib/shrine/plugins/mirroring.rb
