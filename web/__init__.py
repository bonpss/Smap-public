"""The web app behind graph_app.py, split by area: background tasks, middleware, page templates, routes.

graph_app.py stays the entry point (`uvicorn graph_app:app`, `python graph_app.py`): it builds the FastAPI app,
registers the middleware and includes the routers from web/routes/ in the order the routes were declared in."""
