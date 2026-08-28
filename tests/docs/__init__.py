"""Guards for the documentation's executable claims.

Every module here pins something a docs page states as fact: the exact snippet a
tutorial tells a reader to run, the node counts that tutorial quotes, or a
committed artefact the build depends on.  Nothing here launches MD, touches S3, or
reaches the network -- the pattern is ``tests/injection/``'s: build the graph,
inspect it, never run it.

The rule these tests exist to enforce is that **no number in a tutorial is
hand-derived**.  A page quotes what its guard test asserts; when the injector's
arithmetic changes, the test fails and the page is updated from the new value.
"""
