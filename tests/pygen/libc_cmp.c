#include <stdio.h>
#include <limits.h>
#include <string.h>
#include <stdlib.h>
long long g=LLONG_MIN; 
int main(int c,char**v){ char b[100]; long long x=g; int i=INT_MIN; unsigned long long u=x<0?-(unsigned long long)x:x;
 printf("%lld %d %ld %llu %d %llx\n",x,i,(long)x,u,x<0,x); printf("%+d|% d|%05d|%-5d|%.3d|%5.2d|%hhd|%hd|%zu|%p\n",5,5,-42,-42,7,-7,300,70000,(size_t)-1,(void*)0x1234);
 printf("%*d|%-*d|%.*s|%c|%%|%s|%10s|%-10s|%.0d|%#x|%#o|%X\n",6,1,6,2,3,"abcdef",'z',"q","r","s",0,255,8,48879);
 printf("%f %.0f %.10f %e %g %g %g %G %a\n",3.14159,2.5,1.0/3,12345.678,1e-5,100000.0,1e6,1e-10,1.0); printf("%.17g %.3g %g %f %f %5.1f|%-8.2f|%+.1e\n",0.1,1234.5,0.0,1.0/0.0,-0.0,2.25,3.14159,5e-324);
 printf("%.20f %.15e %g %.1f %.2f\n",0.1,1e300,1e300,0.05,2.675); snprintf(b,5,"%s","abcdefgh"); puts(b); printf("%d\n",snprintf(0,0,"%d%s",123,"xx"));
 printf("%lu %ld %d %x\n",strtoul("0xffffffffffffffff",0,0),strtol("-9223372036854775808",0,10),atoi(" -17z"),(unsigned)strtol("077",0,0)); printf("%lld %lld\n",strtoll("9999999999999999999999",0,10),strtoll("-99999999999999999999",0,10));
 printf("%d %d %d\n",strcmp("a","b")<0,memcmp("\xff","\x01",1)>0,strncmp("abc","abd",2)); char m[]="0123456789"; memmove(m+2,m,5); puts(m); memmove(m,m+3,5); puts(m); strcpy(b,"a,b;;c"); for(char*t=strtok(b,",;");t;t=strtok(0,",;")) puts(t);
 int q[]={5,3,9,1}; int cmp(const void*,const void*); qsort(q,4,4,cmp); printf("%d%d%d%d\n",q[0],q[1],q[2],q[3]); char*p=malloc(10); strcpy(p,"hey"); p=realloc(p,100000); puts(p); free(p); int*z=calloc(100,4); printf("%d %s %s\n",z[99],strstr("hello world","o w"),strrchr("a/b/c",'/')); fprintf(stderr,"e\n"); return 3; }
int cmp(const void*a,const void*b){return *(int*)a-*(int*)b;}
