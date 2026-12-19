"""The dupe builder: a model writes the rules of an app, recordings of the real app decide whether they are right.

    lint.py       what a written dupe may contain (no files, no network, nothing memorised from a store)
    judge.py      replay recordings as short tests and compare status, error text, state changes and full answers
    feedback.py   the most useful mistakes, each as its shortest example
    workspace.py  the folder the writer works in: guide, stores, observations of the real app, never the hidden tests
"""
