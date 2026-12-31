..  _locking:

.. WARNING::
  This was added in version 0.7.0 and the API is new. This means its open to breaking changes in future versions until the API is considered stable.


Locking
=======


.. WARNING::
   The implementations provided are **NOT** intented for consistency/synchronization purposes. If you need a locking mechanism focused on consistency, consider implementing your mechanism based on more serious tools like https://zookeeper.apache.org/.


There are a couple of locking implementations than can help you to protect against different scenarios:


..  _redlock:

RedLock
-------

.. autoclass:: aiocache.lock.RedLock
  :members:


..  _optimisticlock:

OptimisticLock
--------------

.. autoclass:: aiocache.lock.OptimisticLock
  :members:

On Valkey, comparing an existing value and replacing it with ``cas()`` runs as
a single Lua script. The client needs permission to load and execute scripts
as well as to read and write the key. If two callers read the same value and
one replaces it with a different value, the other gets an
:class:`aiocache.lock.OptimisticLockError` when it tries to commit.
