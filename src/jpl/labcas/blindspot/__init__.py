# encoding: utf-8

'''🦮 JPL LabCAS Blindspot.'''

from importlib.metadata import PackageNotFoundError, version


try:
    __version__ = VERSION = version('jpl.labcas.blindspot')
except PackageNotFoundError:
    __version__ = VERSION = '0.0.0'
