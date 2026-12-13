// Start the separately installed stdio plugin without reusing its personal session.
import { pathToFileURL } from 'node:url';
import { randomUUID } from 'node:crypto';
import { join } from 'node:path';

const env = process.env;
env.COLAB_STATE_DIR = join(env.COLAB_STATE_DIR, randomUUID());
env.COLAB_MCP_URL = 'https://colaboratory.googleapis.com/mcp';
delete env.COLAB_TOKEN;
delete env.COLAB_DRIVE_API_BASE;
delete env.COLAB_DRIVE_UPLOAD_BASE;
await import(pathToFileURL(env.STARTOWN_MCP_ENTRY).href);
