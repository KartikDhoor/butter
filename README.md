# Butter

> The AI coding agent that runs on the laptop you already own.

Butter is a terminal-based AI coding agent built for ordinary hardware (such as 4 GB VRAM laptops). It works completely offline with local models via Ollama and upgrades to cloud models with an API key.

## Development & CI Commands

Run these commands from the repository root:

### 1. Run Unit Tests & Coverage
```bash
pytest
```
Runs the test suite with coverage reporting across `src/butter`.

### 2. Linting
```bash
ruff check .
```
Checks code against Python standards. To automatically apply fixes:
```bash
ruff check --fix .
```

### 3. Type Checking
```bash
mypy src/butter
```
Performs strict static type checking on the Butter codebase.

### 4. Run Butter CLI Locally
```bash
# In editable install mode:
butter --version

# Or directly via Python module:
python -m butter --version
```
