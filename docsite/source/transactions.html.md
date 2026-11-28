---
chapter: SQL
title: Transactions
---

To use a transaction simply wrap an operation via `Relation#transaction` method:

``` ruby
# rollback happens when any error is raised
users.transaction do |t|
  users.command(:create).call(name: "jane")
end

# manual rollback
users.transaction do |t|
  users.command(:create).call(name: "Jane")
  t.rollback!
end
```

## Binding relations to a transaction view

A transaction (or a savepoint within it) exposes a *transaction view* via
`Transaction#view`. A relation can be bound to that view with `Relation#bind`,
which defers the relation's execution to the view's connection and guarantees
it sees the current transactional state for as long as the scope is open:

``` ruby
users.transaction do |t|
  users.command(:create).call(name: "Jane")

  bound = users.bind(t.view)

  users.transaction(savepoint: true) do |inner|
    # inner view expires when the savepoint scope ends
  end

  bound.to_a # reads through the transaction's connection
end
```

Once the transaction or savepoint scope ends - no matter if it commits or
rolls back - the view expires. Using a relation bound to an expired view
raises `ROM::SQL::TransactionViewExpiredError` instead of silently falling
back to another transaction or a plain connection. Rebind the relation to an
active view (or `unbind` it) to use it again:

``` ruby
users.transaction do |t|
  rebound = bound.bind(t.view)
  rebound.where(name: "Jane").to_a # derived relations keep the binding
end
```

Relations that were never bound keep using the plain connection, exactly as
before.

## Learn more

* [api::rom-sql::SQL/Relation](#transaction)
* [api::rom-sql::SQL/Relation](#bind)
* [api::rom-sql::SQL/Transaction](#view)
