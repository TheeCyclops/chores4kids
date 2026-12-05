"""Versioned, generic stock templates. Loading this module never changes a family."""
from copy import deepcopy
import json
from pathlib import Path


CATALOG_VERSION = 1
ASSET_KEYS = frozenset(('personal-care', 'school', 'bedroom', 'pets-birds',
                        'living-spaces', 'kitchen-dining', 'bathroom', 'laundry',
                        'household-help', 'rewards', 'dog', 'cat', 'chicken', 'bird',
                        'litter-box', 'bed', 'toothbrush', 'soap', 'hairbrush',
                        'backpack', 'book', 'dishes', 'trash-bag', 'broom', 'vacuum',
                        'laundry-basket', 'socks', 'towel', 'toilet-paper', 'recycling',
                        'plant', 'water-bowl', 'table', 'clothes', 'toy-box', 'shoes',
                        'lunchbox', 'sponge'))


def load_catalog():
    """Return an independent copy; bundled definitions are inactive suggestions."""
    with (Path(__file__).with_name('catalog') / 'stock-v1.json').open(encoding='utf-8') as source:
        return deepcopy(json.load(source))


def asset_url(image_key):
    if image_key not in ASSET_KEYS:
        raise ValueError('invalid_catalog_image_key')
    return '/local/chores4kids-assets/' + image_key + '.svg'
