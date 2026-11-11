from flask import Flask
from flask_oidc import OpenIDConnect
from flask_session import Session
from authlib.integrations.flask_client import OAuth
from workers import wsgi
app = Flask(__name__)
@app.get('/')
def home():
    return {'flask_oidc': 'imported', 'session': 'imported'}
Default = wsgi.entrypoint(app)
