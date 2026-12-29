"""human-ai-desk — emergency input killswitch + human/AI workspace separation manager.

Zero-dependency Python 3 (3.9+) package.

Modules
-------
- ``killswitch``      : time-boxed keyboard/input lock killswitch (dry-run by default)
- ``workspace_split`` : human workspace <-> AI-only workspace separation generator
- ``release_ui``      : optional Tk release overlay (click-to-unlock + countdown)
- ``cli``             : ``python3 -m human_ai_desk`` command line interface
"""

__version__ = "1.0.0"
__all__ = ["__version__"]
