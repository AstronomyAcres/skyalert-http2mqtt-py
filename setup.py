"""Packaging for the SkyAlert library and skyalert-http2mqtt"""
import re
from setuptools import setup

with open('SkyAlert/__init__.py', encoding='utf-8') as init:
    VERSION = re.search(r'^__version__ = "([^"]+)"', init.read(), re.M).group(1)

setup(
    name='SkyAlert',
    version=VERSION,
    description='SkyAlert to MQTT Publisher',
    url='https://github.com/AstronomyAcres/skyalert-http2mqtt-py',
    author='Michael J. Kidd',
    license='GPL-3.0',
    scripts=['skyalert-http2mqtt.py'],
    packages=['SkyAlert'],
    install_requires=['paho-mqtt'],
    python_requires='>=3.9',

    classifiers=[
        'Development Status :: 4 - Beta',
        'Intended Audience :: Science/Research',
        'Topic :: Scientific/Engineering :: Astronomy',
        'License :: OSI Approved :: GNU General Public License v3 (GPLv3)',
        'Operating System :: POSIX :: Linux',
        'Programming Language :: Python :: 3',
    ],
)
