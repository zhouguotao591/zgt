using System;
using System.IO;
using System.Globalization;
class PatternSearch {
 static int Main(string[] args) {
  var lines=File.ReadAllLines(args[0]); int n=lines.Length;
  int[,] count=new int[n,6], dir=new int[n,6], sig=new int[n,6], pnl=new int[n,8];
  bool[,] hit=new bool[n,8]; int[] ids=new int[n],days=new int[n]; bool[] eligible=new bool[n];
  for(int i=0;i<n;i++) {var p=lines[i].Split(','); int q=0;ids[i]=int.Parse(p[q++]);days[i]=int.Parse(p[q++]);eligible[i]=p[q++]=="1";
   for(int k=0;k<6;k++){count[i,k]=int.Parse(p[q++]);dir[i,k]=int.Parse(p[q++]);sig[i,k]=int.Parse(p[q++]);}
   for(int k=0;k<8;k++){pnl[i,k]=int.Parse(p[q++]);hit[i,k]=p[q++]=="1";}
  }
  var configs=File.ReadAllLines(args[1]); using(var output=new StreamWriter(args[2])) {
   output.WriteLine("id,net_cents,bets,hits,refunds,drawdown_cents,train_net_cents");
   for(int ci=0;ci<configs.Length;ci++) {
    var p=Array.ConvertAll(configs[ci].Split(','),int.Parse); // id, thresholds4, actions4, order4, confirmation,maxbets,winstop,cooldown
    long net=0,peak=0,dd=0,daily=0,train=0;int bets=0,hits=0,refunds=0,active=0,blocked=0,attempt=0,cooluntil=0,day=-1;
    for(int i=0;i<n;i++) {
     if(i==7000)train=net;
     if(days[i]!=day){day=days[i];daily=0;}
     if(!eligible[i])continue;
     int rule=-1,channel=-1;
     for(int j=0;j<4;j++){int k=p[9+j];if(p[5+k]<0)continue;int ch=k==0?p[13]-1:k+2;if(count[i,ch]>=p[1+k]){rule=k;channel=ch;break;}}
     if(rule<0){active=0;attempt=0;blocked=0;continue;}
     int signature=sig[i,channel]; if(blocked!=signature)blocked=0;
     if(ids[i]<=cooluntil){active=0;attempt=0;continue;}
     if(blocked==signature){active=0;attempt=0;continue;}
     int action=p[5+rule]; if(action==2){active=0;attempt=0;continue;}
     if(active!=signature){active=signature;attempt=0;}
     int direction=dir[i,channel];if(action==1)direction^=1;
     // Same fixed-stake account risk as history_backtest.replay: 100U, 100000U capital, 10000U/day, 15000U drawdown.
     if(10000000+net<10000 || peak-net+10000>1500000 || daily-10000 < -1000000)continue;
     int paid=pnl[i,direction]; net+=paid;daily+=paid;peak=Math.Max(peak,net);dd=Math.Max(dd,peak-net);bets++;if(hit[i,direction])hits++;if(paid==0)refunds++;attempt++;
     if(attempt>=p[14] || p[15]==1 && paid>0){blocked=active;cooluntil=ids[i]+p[16];active=0;attempt=0;}
    }
    output.WriteLine(p[0]+","+net+","+bets+","+hits+","+refunds+","+dd+","+train);
    if((ci+1)%10000==0)Console.WriteLine("evaluated "+(ci+1)+" / "+configs.Length);
   }
  }return 0;
 }
}
