"""Socket-free transport for the actual BaseHTTPRequestHandler and service lifecycle.

Only the listening socket/accept loop is replaced. Raw HTTP bytes still pass through
stdlib request parsing, every production handler, cookies, headers and response parser.
"""
import http.client
import io
import threading

import pytest


class MemorySocket:
    def __init__(self, content=b''):
        self.input=io.BytesIO(content)
        self.output=bytearray()

    def makefile(self, *args, **kwargs):
        return self.input

    def sendall(self, data):
        self.output.extend(data)

    def settimeout(self, value):
        pass


class MemoryHTTPServer:
    next_port=48000

    def __init__(self,address,handler):
        assert address==('127.0.0.1',0)
        MemoryHTTPServer.next_port+=1
        self.server_port=MemoryHTTPServer.next_port
        self.server_address=(address[0],self.server_port)
        self.handler=handler
        self.stopped=threading.Event()
        self.closed=False

    def serve_forever(self, **kwargs):
        self.stopped.wait(20)

    def shutdown(self):
        self.stopped.set()

    def server_close(self):
        self.closed=True

    def exchange(self,method,path,body,headers):
        if self.closed:
            raise ConnectionRefusedError('memory listener closed')
        head=dict(headers)
        head.setdefault('Host','127.0.0.1:'+str(self.server_port))
        if body is not None:head.setdefault('Content-Length',str(len(body)))
        raw=(method+' '+path+' HTTP/1.1\r\n'+''.join(k+': '+str(v)+'\r\n' for k,v in head.items())+'\r\n').encode('utf-8')+(body or b'')
        sock=MemorySocket(raw)
        self.handler(sock,('127.0.0.1',50000),self)
        response=http.client.HTTPResponse(MemorySocket(bytes(sock.output)))
        response.begin()
        return response.status,dict(response.getheaders()),response.read()


@pytest.fixture
def memory_http(monkeypatch):
    import toolbox.organizer.server as module
    monkeypatch.setattr(module,'ThreadingHTTPServer',MemoryHTTPServer)
