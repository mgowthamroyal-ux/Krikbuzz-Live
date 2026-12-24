"""Generate both the static preview and server's shared T20 chase fixture."""
import json
from pathlib import Path

overs = [
    "140111","002211","461101","110W12","042101","110141",
    "4W2111","111400","411110","602111","120211","411W22",
    "611000","102211","411401","42W211","111401","621401",
    "011241","401106"
]
totals = [8,7,13,5,8,9,9,7,8,11,8,10,9,7,11,10,8,14,9,12]
batters = ["Arjun", "Vihaan", "Dev", "Sameer", "Aditya", "Rohan"]
bowlers = ["J. Cole", "A. Lee", "M. Brook", "D. Smith", "C. Taylor"]
fixture=[]
strike,other,next_in=0,1,2
runs=wickets=legal=0
for over,pattern in enumerate(overs):
    before=runs
    for j,value in enumerate(pattern):
        # Three wides and one no-ball. Each adds an extra without a legal ball.
        extra={(1,0):"wide",(5,2):"no-ball",(10,1):"wide",(12,2):"wide"}.get((over,j))
        for kind in ([extra,value] if extra else [value]):
            good=kind not in ("wide","no-ball")
            wicket=kind=="W"
            n=0 if wicket else int(kind) if good else 1
            batter=batters[strike]
            if good: legal+=1
            if wicket:
                wickets+=1
                strike=next_in
                next_in+=1
            elif good and n%2: strike,other=other,strike
            runs+=n
            if good and j==5: strike,other=other,strike
            line={"0":"Dot ball. No run.","1":"A single to keep the score moving.",
                  "2":"Two runs added to the total.","4":"Four! A welcome boundary.",
                  "6":"Six! Over the ropes.","W":f"Wicket! {batter} is out.",
                  "wide":"Wide. One extra for India.","no-ball":"No-ball. India gain an extra."}[kind]
            if (over,j)==(17,0): line="Six over deep midwicket!"
            if (over,j)==(17,1): line="Two runs through long-on."
            fixture.append(dict(over=over+1,ball=j+1,label=f"{over}.{j+1}" if good else f"{over}.{j} +",
                                legal=good,legalBalls=legal,extra=kind if not good else None,
                                runs=n,wicket=wicket,total=runs,wickets=wickets,
                                batter=batter,bowler=bowlers[over%5],commentary=line))
    assert runs-before==totals[over], (over+1,runs-before,totals[over])
assert runs==183 and wickets==4 and legal==120
Path(__file__).with_name('dist').joinpath('match.json').write_text(json.dumps(fixture,indent=1))
