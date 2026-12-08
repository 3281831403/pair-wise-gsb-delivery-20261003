hello: hello.c bye.c
	gcc hello.c bye.c -g -o pygdbmiapp.a

.PHONY: twothreads
twothreads: pygdbmiapp_twothreads.exe

pygdbmiapp_twothreads.exe: twothreads.c
	gcc twothreads.c -g -O0 -pthread -o pygdbmiapp_twothreads.exe
