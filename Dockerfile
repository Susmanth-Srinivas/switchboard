# One image for everything. Terraform starts it four times with a different command:
# the planner, the SQL agent, the verifier, and MCP Toolbox next to the SQL agent.
FROM python:3.13-slim

RUN pip install --no-cache-dir uv==0.11.32
WORKDIR /app

# The packages come first, so a change to our own code does not install them again.
COPY pyproject.toml uv.lock ./
RUN uv sync --locked --no-dev --no-cache
ENV PATH="/app/.venv/bin:$PATH" PYTHONUNBUFFERED=1

COPY tools.yaml ./
COPY switchboard ./switchboard

# A bug in the agent should not run as root.
RUN useradd agent
USER agent

CMD ["python", "-m", "switchboard.planner_server"]
