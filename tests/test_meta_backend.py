import json

import pytest

from slidge_instagram.meta_backend import MetaBackend, MetaBackendError


@pytest.mark.asyncio
async def test_backend_process_request_and_error(tmp_path):
    executable = tmp_path / "backend"
    executable.write_text(
        "#!/usr/bin/env python3\n"
        "import json, sys\n"
        "for line in sys.stdin:\n"
        "    req = json.loads(line)\n"
        "    if req['method'] == 'event':\n"
        "        print(json.dumps({'event': 'delta', 'data': {'text': 'hi'}}), flush=True)\n"
        "    result = {'id': req['id']}\n"
        "    result.update({'error': 'failed'} if req['method'] == 'fail' "
        "else {'result': req['params']})\n"
        "    print(json.dumps(result), flush=True)\n"
    )
    executable.chmod(0o700)
    backend = MetaBackend(executable)
    await backend.start()
    try:
        assert await backend.call("test", {"message": "hello"}) == {"message": "hello"}
        with pytest.raises(MetaBackendError, match="failed"):
            await backend.call("fail")
        assert await backend.call("test", {"number": 2}) == json.loads('{"number": 2}')
        await backend.call("event")
        assert await backend.events.get() == {"event": "delta", "data": {"text": "hi"}}
    finally:
        await backend.close()
