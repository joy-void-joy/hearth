"""Spotify's Web API, and the MCP server agents get for an account someone lent them.

Each of these runs as a program of its own, for one account: `python -m wick.spotctl.login` logs someone in, in two
steps, and `python -m wick.spotctl.server` is the server. `SPOTIFY_FOLDER` says where that account's login is, and
`SPOTIFY_WHOSE` whose it is. There's no other place either looks, so neither can come upon anyone else's.
"""
