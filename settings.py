from json import dump, load

try:
    from types import NoneType
except ImportError:  # Python < 3.10
    NoneType = type(None)

PATH = 'settings/settings.json'
DEFAULT_SETTINGS = {
    'max_files' : 10,
    'log_level' : 'info',
    'refresh_rate' : 2000,
    'max_size' : 2000,
    'active_fans' : None,
    'zfs_disk_names' : "short"
}

def create_default():
    with open(PATH, 'w') as f:
        dump(DEFAULT_SETTINGS, f)

def read_settings():
    with open(PATH, 'r') as f:
        return load(f)

def edit_settings(settings :dict):
    with open(PATH, 'w') as f:
        dump(settings, f)

def settings_dict_is_valid(settings):
    """Pure check of a settings dict against DEFAULT_SETTINGS.

    ``settings_are_valid()`` is a thin file-reading wrapper around this,
    so the validation can be tested without a settings file on disk.
    """
    if (type(settings) != type(DEFAULT_SETTINGS) or len(settings) != len(DEFAULT_SETTINGS)):
        return False

    for key in settings.keys():
        if key not in DEFAULT_SETTINGS:
            return False
        if key == "active_fans":
            if type(settings[key]) != NoneType and type(settings[key]) != str:
                return False
        elif key == "zfs_disk_names":
            if type(settings[key]) != str or settings[key] not in {"short", "full"}:
                return False
        elif type(settings[key]) != type(DEFAULT_SETTINGS[key]):
            return False

    return True

def settings_are_valid():
    return settings_dict_is_valid(read_settings())

#Riccardo Luongo, 29/05/2025
