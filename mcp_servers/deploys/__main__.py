from mcp_servers.common import serve_stdio
from mcp_servers.deploys import create_server

serve_stdio(create_server())
