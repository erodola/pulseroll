API Reference
=============

Public symbols exported by :mod:`pulseroll`.

.. toctree::
   :maxdepth: 2

   furnace
   famitracker
   ahx
   dmf
   vt2
   goattracker
   bambootracker
   rad
   a2m
   lsdj
   uge
   arkos
   sf2

Loading & Probing
-----------------

.. automodule:: pulseroll.loader
   :members:

.. automodule:: pulseroll.probe
   :members:

Standalone Instruments & Patches
--------------------------------

.. automodule:: pulseroll.instruments
   :members:

.. automodule:: pulseroll.formats.opl
   :members:

Core Data Model
---------------

.. automodule:: pulseroll.types
   :members:

.. automodule:: pulseroll.effects
   :members:

.. automodule:: pulseroll.song
   :members:

Timing Engine & Analysis
------------------------

.. automodule:: pulseroll.timing
   :members:

.. automodule:: pulseroll.timeline
   :members:

.. automodule:: pulseroll.analysis
   :members:

.. automodule:: pulseroll.lint
   :members:

Optimization, Stems & Concatenation
-----------------------------------

.. automodule:: pulseroll.optimize
   :members:

.. automodule:: pulseroll.stems
   :members:

Export & Inspection CLI
-----------------------

.. automodule:: pulseroll.export
   :members:

.. automodule:: pulseroll.html_report
   :members:

.. automodule:: pulseroll.midi
   :members:

.. automodule:: pulseroll.cli
   :members:

PCM & Wavetables
----------------

.. automodule:: pulseroll.pcm
   :members:

Views
-----

.. automodule:: pulseroll.views
   :members:

Exceptions
----------

.. automodule:: pulseroll.errors
   :members:
   :show-inheritance:

API Stability & Versioning Policy
---------------------------------

Starting with ``v1.0.0``, ``pulseroll`` follows Semantic Versioning (``MAJOR.MINOR.PATCH``):

- **Covered by the public API contract**: all symbols listed in ``pulseroll.__all__``,
  all symbols listed in each ``pulseroll.formats.<format>.__all__``, documented public
  attributes and methods on :class:`~pulseroll.song.Song` subclasses, dataclasses, views,
  and the :exc:`~pulseroll.errors.PulserollError` exception hierarchy.
- **Private / excluded from SemVer**: any ``_``-prefixed module (such as ``_io``,
  ``_binary``, ``_validation``, ``_diff``), ``_``-prefixed attribute or method, and
  internal helper signatures.
- **Deprecations**: deprecated public APIs emit :class:`DeprecationWarning` for at least
  one minor release before removal in the next major (``v2.0.0``) release.

