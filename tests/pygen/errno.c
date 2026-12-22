#include <errno.h>
#include <stdio.h>
#include <unistd.h>
int main(void){ FILE*f=fopen("/nonexist/x","r"); printf("%d %d\n",f!=NULL,errno); errno=0; printf("%d\n",errno); int r=(int)write(77,"x",1); printf("%d %d\n",r,errno); return 0;}
