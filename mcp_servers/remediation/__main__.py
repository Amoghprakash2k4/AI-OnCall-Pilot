from mcp_servers.common import serve_stdio
from mcp_servers.remediation import create_server

serve_stdio(create_server())
