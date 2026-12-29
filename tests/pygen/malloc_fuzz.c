/* random malloc/calloc/realloc/free with contents checked */
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
static unsigned s; static unsigned r(void){s=s*1103515245u+12345u;return s>>8;}
int main(int c,char**v){int n=atoi(v[1]),i,k;static unsigned char*p[300];static int z[300];s=atoi(v[2]);
for(i=0;i<n;i++){k=r()%300;int op=r()%4;int sz=r()%(r()%20?200:9000)+1;
 if(p[k]){int j;for(j=0;j<z[k];j++)if(p[k][j]!=(unsigned char)(k+j)){printf("испорчено на шаге %d\n",i);return 1;}}
 if(op==0||!p[k]){free(p[k]);p[k]=(r()&1)?calloc(1,sz):malloc(sz);z[k]=sz;}
 else if(op==1){free(p[k]);p[k]=0;z[k]=0;}
 else {p[k]=realloc(p[k],sz);{int j;for(j=0;j<sz&&j<z[k];j++)if(p[k][j]!=(unsigned char)(k+j)){printf("realloc испортил на шаге %d\n",i);return 1;}}z[k]=sz;}
 if(p[k]){int j;if((unsigned long)p[k]&15){puts("выравнивание");return 1;}for(j=0;j<z[k];j++)p[k][j]=k+j;}}
puts("цел");return 0;}
