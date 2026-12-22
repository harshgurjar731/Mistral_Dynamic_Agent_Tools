"""
The System Catalog (design §6): what each connected system holds, which
business system each connection serves, and copies of it for tests.

    from app.systems import catalog, discovery, linking, copies

* ``discovery.discover(name)`` / ``ensure(name)`` — read a connection's tables,
  keys, CHECK-constraint domains, sample rows (masked) and fingerprints into
  ``sys_systems`` / ``sys_entities`` / ``sys_samples``;
* ``catalog`` — entities, fields, domains, ``describe_for_prompt`` and a
  person's corrections;
* ``linking`` — business system name → connection, and the access check;
* ``copies`` — masked copies for tests, used by the gateway in ``copy`` mode;
* ``rows.find_rows`` — rows matching a scenario's preconditions.
"""
