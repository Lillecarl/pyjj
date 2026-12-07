"""Sanity check that the pyjj wrapper re-exports version info correctly."""

import pyjj


def test_version_attrs_agree():
    assert pyjj.raw.VERSION == pyjj.__version__
    assert pyjj.raw.VERSION  # non-empty
