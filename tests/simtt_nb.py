import time as _t, fonbet_scanner as F; F.BOARD=False
T=[1_796_900_000.0]; _t.time=lambda: T[0]
sports=[{"id":3,"name":"Настольный теннис"},{"id":30,"parentId":3,"name":"Чехия. TT Star Series"}]
ev=[{"id":7,"sportId":30,"team1":"Новак Я","team2":"Свобода П","place":"live"}]+\
   [{"id":70+i,"parentId":7,"sportId":30,"name":f"{i}-й сет","place":"live"} for i in range(1,6)]
line=F.Line(); tt=F.TTScanner(F.db_open(),F.Telegram({}))
first=[True]
def step(s1,s2,done,cur,mo,so,fin=False,started=True):
    T[0]+=20
    comm=("(" + " ".join(f"{a}-{b}" for a,b in done) + ")" if done else "") + (" ИТОГ" if fin else "")
    if not started: comm="Не начался"
    curno=s1+s2+1
    misc=[{"id":7,"score1":s1,"score2":s2,"comment":comm,"fin":fin}]+([{"id":70+curno,"score1":cur[0],"score2":cur[1]}] if curno<=5 else [])
    if not started: misc[0]["st1"]="notStarted"
    cf=[{"e":7,"factors":[{"f":921,"v":mo[0]},{"f":923,"v":mo[1]}]}]+[{"e":70+n,"factors":[{"f":921,"v":a},{"f":923,"v":b}]} for n,(a,b) in so.items()]
    d={"eventMiscs":misc,"customFactors":cf}
    if first[0]: d.update(sports=sports,events=ev); first[0]=False
    line.apply(d,False); tt.process(line)
step(0,0,[],(0,0),(2.3,1.6),{1:(2.3,1.6)},started=False)          # до матча: фаворит — Свобода
step(0,0,[],(3,1),(2.1,1.7),{1:(2.0,1.8)})
for a in range(4,9): step(0,0,[],(a,1),(1.9,1.9),{1:(1.6,2.3),2:(2.2,1.65)})   # серия Новака 5 очков
step(1,0,[(11,5)],(5,5),(1.6,2.3),{2:(2.0,1.8),3:(2.1,1.7)})
step(1,1,[(11,5),(4,11)],(6,1),(1.8,2.0),{3:(1.5,2.6),4:(2.1,1.7)})   # проиграл сет, ведёт 6:1 -> камбэк
step(2,1,[(11,5),(4,11),(11,7)],(3,3),(1.4,2.9),{4:(1.8,2.0)})
step(3,1,[(11,5),(4,11),(11,7),(11,9)],(0,0),(1.01,15),{},fin=True)
print("ставок:", tt.db.execute("select market,sel,odd,round(ev),result,pnl from bets").fetchall())
print("сигналы:", tt.db.execute("select kind,text from signals").fetchall())
