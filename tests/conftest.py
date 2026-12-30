from importlib.util import find_spec

# The ring rules are also tested where the packages of the service are not installed.
pytest_plugins = ["testkit.plugin"] if find_spec("psycopg") else []
