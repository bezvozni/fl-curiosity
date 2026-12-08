"""The collector every platform runs, and the contract of its page kinds.

- ``kind``: the contract of one page kind (``Kind``);
- ``site``: what differs between platforms (``Site``, ``Follow``);
- ``pages``: queue, save and file pages in the result database;
- ``incidents``: debug files of failures;
- ``collector``: the workers, heartbeat and self-recovery;
- ``cli``: a platform's command line.
"""
