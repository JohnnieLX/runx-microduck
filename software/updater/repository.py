"""Single source of truth for the public software-update release location.

The updater, tests, fixture server and publishing scripts must all derive the
catalog/asset URLs from this module.  Keeping the repository name here prevents
a release from being accepted by tests while the board still polls another
repository (or vice versa).
"""
REPOSITORY='JohnnieLX/runx-microduck'
PREFIX='microduck-software-v'
CATALOG=f'https://api.github.com/repos/{REPOSITORY}/releases?per_page=100'

def release_tag(version):
    return PREFIX+version

def asset_name(version):
    return f'{version}.software-update.tar'

def asset_url(tag,name):
    return f'https://github.com/{REPOSITORY}/releases/download/{tag}/{name}'

def release_url(version):
    tag=release_tag(version)
    return asset_url(tag,asset_name(version))
