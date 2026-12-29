#include <stdio.h>
#include <stdlib.h>
#include <unistd.h>
int main(){int i;char*p;for(i=0;i<3;i++){p=getcwd(0,0);puts(p&&*p=='/'?"есть":"нет");free(p);p=malloc(100);free(p);}printf("%lu\n",(unsigned long)malloc(1)&15);return 0;}
