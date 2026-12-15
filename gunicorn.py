bind = "0.0.0.0:5000"
graceful_timeout = 3000
limit_request_line = 0
loglevel = "debug"
# Initialize the database pool and file observer in the worker. Forking an
# initialized app can share MariaDB sockets across master and worker processes.
preload_app = False
raw_env = ["TERM=screen"]
timeout = 3000
workers = 1
