"""
Database connections — the user's own databases, connected once and used by
the agents and workflows built for them.

A build that has to read or write the user's data (an orders database, a claims
system) asks for a connection the same way it asks for an API key
(``app.build_prereqs``, category ``database``). The user picks one they already
connected, or connects one from a form — engine, host, port, database, user,
password, SSL — tested before it is saved, with the tables it can see listed.

What is stored where:

* the connection row (``models.DatabaseConnection``): engine, host, port,
  database, user, access (read-only or read-write), a schema snapshot. Never a
  password.
* the full connection URL, password included, in the vault as a
  ``connection_string`` entry named ``<NAME>_URL`` — encrypted, audited, and
  resolved only when a query runs. A deployment package reads the same name
  from its environment instead.

How builds use a connection:

* an agent gets the native tools ``query_database`` and ``describe_database``
  (``tools``) and is told the connection's name and tables;
* a workflow step that reads or writes it becomes a **database query
  activity** (``models.DatabaseQuery``): one parameterised SQL statement,
  written at planning time against the real schema, run by the platform — so
  the step is deterministic, needs no model at run time, and its code is never
  generated (generated code may not open network connections).

Generated tool and activity code never connects to a database itself.

    models    the two tables
    engines   supported engines, URL composition, connect / test / introspect / run
    store     connections: CRUD, the vault entry, the schema snapshot
    queries   saved query activities: CRUD and their tool specification
    tools     the native executors
"""
