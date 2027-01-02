#requires -Version 5.1

[CmdletBinding()]
param(
    [Parameter(Mandatory = $true)]
    [object]$Illustrator,

    [Parameter(Mandatory = $true)]
    [string]$RootGroupName,

    [Parameter(Mandatory = $true)]
    [string]$CachePath,

    [Parameter(Mandatory = $true)]
    [string]$ApprovedSvg,

    [Parameter(Mandatory = $true)]
    [string]$OutputReport,

    [switch]$RepairText
)

$ErrorActionPreference = 'Stop'
$diagnosticHelpers = Join-Path $PSScriptRoot 'layout_diagnostics.ps1'
. $diagnosticHelpers
$cacheFile = (Resolve-Path -LiteralPath $CachePath).Path
$svgFile = (Resolve-Path -LiteralPath $ApprovedSvg).Path
$reportFile = [IO.Path]::GetFullPath($OutputReport)
$cache = Get-Content -LiteralPath $cacheFile -Raw -Encoding UTF8 | ConvertFrom-Json
[xml]$svg = Get-Content -LiteralPath $svgFile -Raw -Encoding UTF8

$atomsBySourceId = @{}
foreach ($atom in $cache.atoms) {
    if (-not [string]::IsNullOrWhiteSpace([string]$atom.sourceId)) {
        $atomsBySourceId[[string]$atom.sourceId] = $atom
    }
}

$entries = @()
$textNodes = $svg.SelectNodes("//*[local-name()='text']")
foreach ($node in $textNodes) {
    $id = [string]$node.GetAttribute('id')
    $containerId = [string]$node.GetAttribute('data-container-id')
    if ([string]::IsNullOrWhiteSpace($id) -or -not $atomsBySourceId.ContainsKey($id)) { continue }
    $fontSize = 16.0
    if (-not [double]::TryParse([string]$node.GetAttribute('font-size'), [Globalization.NumberStyles]::Float, [Globalization.CultureInfo]::InvariantCulture, [ref]$fontSize)) {
        $fontSize = 16.0
    }
    $allowed = @()
    $allowedRaw = [string]$node.GetAttribute('data-overlap-allow')
    if (-not [string]::IsNullOrWhiteSpace($allowedRaw)) {
        $allowed = @($allowedRaw -split ',' | ForEach-Object { $_.Trim() } | Where-Object { $_ })
    }
    $entries += [ordered]@{
        id = $id
        objectName = [string]$atomsBySourceId[$id].objectName
        containerId = $containerId
        layoutGroup = [string]$node.GetAttribute('data-layout-group')
        containerObjectName = if ([string]::IsNullOrWhiteSpace($containerId)) {
            ''
        } elseif ($atomsBySourceId.ContainsKey($containerId)) {
            [string]$atomsBySourceId[$containerId].objectName
        } else {
            '__MISSING_CONTAINER__' + $containerId
        }
        originalText = [string]$node.InnerText
        originalFontSize = $fontSize
        fontFamily = [string]$atomsBySourceId[$id].text.fontFamily
        fontWeight = [string]$atomsBySourceId[$id].text.fontWeight
        fontStyle = [string]$atomsBySourceId[$id].text.fontStyle
        fontFloor = [Math]::Max(8.0, $fontSize * 0.75)
        paddingMultiple = 0.5
        allowedOverlapIds = $allowed
    }
}

$obstacles = @()
foreach ($node in $svg.SelectNodes("//*")) {
    $id = [string]$node.GetAttribute('id')
    $role = [string]$node.GetAttribute('data-collision-role')
    # Opt-in raster panels are obstacles by default, matching the SVG preflight.
    if ([string]::IsNullOrWhiteSpace($role) -and $node.LocalName -eq 'image') { $role = 'obstacle' }
    if ([string]::IsNullOrWhiteSpace($id) -or -not $atomsBySourceId.ContainsKey($id)) { continue }
    if ($role -notin @('obstacle', 'connector', 'arrow', 'icon', 'node', 'frame')) { continue }
    $atom = $atomsBySourceId[$id]
    $paintNames = @()
    if (@($atom.paintParts).Count -le 1) {
        $paintNames = @([string]$atom.objectName)
    } else {
        for ($paintIndex = 0; $paintIndex -lt @($atom.paintParts).Count; $paintIndex++) {
            $paintNames += "$([string]$atom.objectName)_P$paintIndex"
        }
    }
    $allowed = @()
    $allowedRaw = [string]$node.GetAttribute('data-overlap-allow')
    if (-not [string]::IsNullOrWhiteSpace($allowedRaw)) {
        $allowed = @($allowedRaw -split ',' | ForEach-Object { $_.Trim() } | Where-Object { $_ })
    }
    $obstacles += [ordered]@{
        id = $id
        objectNames = $paintNames
        role = $role
        layoutGroup = [string]$node.GetAttribute('data-layout-group')
        allowedOverlapIds = $allowed
    }
}

$configuration = [ordered]@{
    rootGroupName = $RootGroupName
    repairText = $RepairText.IsPresent
    entries = $entries
    obstacles = $obstacles
}
$payload = ConvertTo-Json $configuration -Compress -Depth 12
$script = @"
(function(){
  var c=$payload;
  function findRoot(){
    var d=app.activeDocument;
    for(var i=0;i<d.groupItems.length;i+=1){try{if(d.groupItems[i].name===c.rootGroupName)return d.groupItems[i];}catch(ignore){}}
    return null;
  }
  // Single-pass DOM index avoids O(N^2) recursive Illustrator collection walks.
  function indexNamedItems(container,map){
    try{
      var items=container.pageItems;
      for(var p=0;p<items.length;p+=1){
        var item=items[p];
        if(item&&item.name&&!map[item.name])map[item.name]=item;
        if(item&&item.typename==='GroupItem')indexNamedItems(item,map);
      }
    }catch(ignorePage){}
  }
  function bounds(item){var b=item.visibleBounds;return {l:b[0],t:b[1],r:b[2],b:b[3]};}
  function shiftBounds(b,dx,dy){return {l:b.l+dx,t:b.t+dy,r:b.r+dx,b:b.b+dy};}
  function boundsFit(t,b,pad){
    return t.l>=b.l+pad-0.5&&t.r<=b.r-pad+0.5&&t.t<=b.t-pad+0.5&&t.b>=b.b+pad-0.5;
  }
  function intersects(a,b){return Math.min(a.r,b.r)-Math.max(a.l,b.l)>0.5&&Math.min(a.t,b.t)-Math.max(a.b,b.b)>0.5;}
  function segmentHits(x1,y1,x2,y2,b){
    var dx=x2-x1,dy=y2-y1,lo=0,hi=1,p=[-dx,dx,-dy,dy],q=[x1-b.l,b.r-x1,y1-b.b,b.t-y1];
    for(var i=0;i<4;i++){if(Math.abs(p[i])<1e-9){if(q[i]<0)return false;continue;}var r=q[i]/p[i];if(p[i]<0)lo=Math.max(lo,r);else hi=Math.min(hi,r);if(lo>hi)return false;}return true;
  }
  function obstacleHits(textBounds,obs){
    if(obs.segments!==null){
      if(!intersects(textBounds,obs.bounds))return false;
      for(var i=0;i<obs.segments.length;i+=1){
        var s=obs.segments[i];
        if(segmentHits(s[0],s[1],s[2],s[3],textBounds))return true;
      }
      return false;
    }
    return intersects(textBounds,obs.bounds);
  }
  // Always re-read native Illustrator visibleBounds after any text mutation so
  // cached bounds can never drift from real rendered geometry.
  function refreshTextBounds(resolvedItem){
    resolvedItem.bounds=bounds(resolvedItem.text);
    return resolvedItem.bounds;
  }
  function centerText(resolvedItem,boxBounds){
    var t=refreshTextBounds(resolvedItem);
    var tx=(boxBounds.l+boxBounds.r-t.l-t.r)/2;
    var ty=(boxBounds.t+boxBounds.b-t.t-t.b)/2;
    if(Math.abs(tx)>0.01||Math.abs(ty)>0.01){
      resolvedItem.text.translate(tx,ty);
      refreshTextBounds(resolvedItem);
    }
  }
  function splitText(value){
    var words=value.replace(/[\r\n]+/g,' ').split(/\s+/),best=-1,difference=1e9,total=value.length;
    if(words.length<2)return null;
    var used=0;
    for(var i=0;i<words.length-1;i+=1){used+=words[i].length+(i?1:0);var d=Math.abs(total/2-used);if(d<difference){difference=d;best=i;}}
    if(best<0)return null;
    return words.slice(0,best+1).join(' ')+'\r'+words.slice(best+1).join(' ');
  }
  function centerGroup(items,boxBounds){
    var l=1e20,r=-1e20,t=-1e20,bot=1e20;
    for(var i=0;i<items.length;i+=1){var v=refreshTextBounds(items[i]);l=Math.min(l,v.l);r=Math.max(r,v.r);t=Math.max(t,v.t);bot=Math.min(bot,v.b);}
    var tx=(boxBounds.l+boxBounds.r-l-r)/2,ty=(boxBounds.t+boxBounds.b-t-bot)/2;
    if(Math.abs(tx)>0.01||Math.abs(ty)>0.01){
      for(var z=0;z<items.length;z+=1){items[z].text.translate(tx,ty);refreshTextBounds(items[z]);}
      return 1;
    }
    return 0;
  }
  var fontIndexByKey=null,fontCache={};
  function buildFontIndex(){
    fontIndexByKey={};
    var total=app.textFonts.length;
    for(var i=0;i<total;i+=1){try{
      var candidate=app.textFonts[i];
      var candidateFamily=(candidate.family||candidate.name||'').toLowerCase();
      var candidateName=(candidate.name||'').toLowerCase();
      var item={font:candidate,family:candidateFamily,name:candidateName,style:(candidate.style||'').toLowerCase()};
      if(candidateFamily){if(!fontIndexByKey[candidateFamily])fontIndexByKey[candidateFamily]=[];fontIndexByKey[candidateFamily].push(item);}
      if(candidateName&&candidateName!==candidateFamily){if(!fontIndexByKey[candidateName])fontIndexByKey[candidateName]=[];fontIndexByKey[candidateName].push(item);}
    }catch(ignoreFont){}}
  }
  function resolveTextFont(entry){
    var preferred=entry.fontFamily||'Arial',preferredLower=preferred.toLowerCase();
    var weight=String(entry.fontWeight||'').toLowerCase(),fontStyle=String(entry.fontStyle||'').toLowerCase();
    var wantsBold=weight.indexOf('bold')>=0||parseInt(weight,10)>=600;
    var wantsItalic=fontStyle.indexOf('italic')>=0||fontStyle.indexOf('oblique')>=0;
    var cacheKey=preferredLower+'|'+(wantsBold?'1':'0')+'|'+(wantsItalic?'1':'0');
    if(fontCache.hasOwnProperty(cacheKey))return fontCache[cacheKey];
    if(fontIndexByKey===null)buildFontIndex();
    var list=fontIndexByKey[preferredLower]||[],best=null,bestScore=-100000;
    for(var i=0;i<list.length;i+=1){
      var f=list[i],styleLower=f.style;
      var candidateBold=styleLower.indexOf('bold')>=0||styleLower.indexOf('semibold')>=0||styleLower.indexOf('demi')>=0;
      var candidateHeavy=styleLower.indexOf('black')>=0||styleLower.indexOf('heavy')>=0;
      var candidateItalic=styleLower.indexOf('italic')>=0||styleLower.indexOf('oblique')>=0;
      var candidateCondensed=styleLower.indexOf('narrow')>=0||styleLower.indexOf('condensed')>=0;
      var score=0;
      if(f.family===preferredLower)score+=100;if(f.name===preferredLower)score+=10;
      score+=candidateBold===wantsBold?40:-40;score+=candidateItalic===wantsItalic?40:-40;
      if(!wantsBold&&!wantsItalic&&(styleLower==='regular'||styleLower==='roman'||styleLower==='normal'))score+=30;
      if(wantsBold&&styleLower==='bold')score+=30;
      if(wantsItalic&&!wantsBold&&styleLower==='italic')score+=30;
      if(wantsBold&&wantsItalic&&styleLower==='bold italic')score+=30;
      if(candidateHeavy)score-=80;if(candidateCondensed)score-=40;
      if(score>bestScore){best=f.font;bestScore=score;}
    }
    if(best===null){try{best=app.textFonts.getByName('ArialMT');}catch(ignoreFallbackFont){}}
    fontCache[cacheKey]=best;
    return best;
  }
  function canonicalContent(value){return String(value||'').replace(/\r\n/g,'\r').replace(/\n/g,'\r');}
  var root=findRoot();if(root===null)return 'ERROR|ROOT_NOT_FOUND';
  var itemsByName={};
  indexNamedItems(root,itemsByName);
  var repairCount=0,issues=[],resolved=[],groups={},boxBoundsMap={};
  for(var i=0;i<c.entries.length;i+=1){
    var e=c.entries[i];
    var textItem=itemsByName[e.objectName]||null;
    var boxItem=e.containerObjectName?(itemsByName[e.containerObjectName]||null):null;
    if(textItem===null||(e.containerObjectName&&boxItem===null)){issues.push('MISSING:'+e.id);continue;}
    var approvedContent=canonicalContent(e.originalText),currentContent=canonicalContent(textItem.contents);
    if(currentContent!==approvedContent&&c.repairText){textItem.contents=approvedContent;repairCount+=1;currentContent=canonicalContent(textItem.contents);}
    if(currentContent!==approvedContent)issues.push('TEXT_CONTENT_MISMATCH:'+e.id);
    var expectedFont=resolveTextFont(e);
    if(expectedFont===null){issues.push('FONT_UNAVAILABLE:'+e.id);}
    else{
      var currentFontName='';try{currentFontName=String(textItem.textRange.characterAttributes.textFont.name);}catch(ignoreCurrentFont){}
      if(currentFontName!==String(expectedFont.name)&&c.repairText){textItem.textRange.characterAttributes.textFont=expectedFont;repairCount+=1;currentFontName=String(textItem.textRange.characterAttributes.textFont.name);}
      if(currentFontName!==String(expectedFont.name))issues.push('FONT_MISMATCH:'+e.id);
    }
    var resolvedItem={entry:e,text:textItem,box:boxItem,bounds:bounds(textItem)};
    resolved.push(resolvedItem);
    if(boxItem!==null){
      if(!boxBoundsMap[e.containerObjectName])boxBoundsMap[e.containerObjectName]=bounds(boxItem);
      if(!groups[e.containerObjectName])groups[e.containerObjectName]=[];
      groups[e.containerObjectName].push(resolvedItem);
    }
  }
  for(var groupName in groups){if(!groups.hasOwnProperty(groupName))continue;
    var group=groups[groupName],boxBounds=boxBoundsMap[groupName];
    if(group.length===1){
      var one=group[0],current=Number(one.text.textRange.characterAttributes.size),floor=Math.max(8.0,current*0.75);
      if(!boundsFit(one.bounds,boxBounds,current*Number(one.entry.paddingMultiple))&&c.repairText){
        centerText(one,boxBounds);repairCount+=1;current=Number(one.text.textRange.characterAttributes.size);
        var singlePad=current*Number(one.entry.paddingMultiple);
        if(one.bounds.r-one.bounds.l>boxBounds.r-boxBounds.l-2*singlePad){
          var wrapped=splitText(String(one.text.contents));if(wrapped!==null){one.text.contents=wrapped;repairCount+=1;centerText(one,boxBounds);}
        }
        while(current-0.5>=floor&&!boundsFit(one.bounds,boxBounds,current*Number(one.entry.paddingMultiple))){
          current-=0.5;one.text.textRange.characterAttributes.size=current;centerText(one,boxBounds);repairCount+=1;
        }
      }
    }else if(c.repairText){
      // Multiple SVG text atoms in one box are intentional title/subtitle
      // stacks. Move them as one block; centering each atom would collapse all
      // lines onto the same baseline.
      repairCount+=centerGroup(group,boxBounds);
      for(var gp=0;gp<group.length;gp+=1)group[gp].floor=Math.max(8.0,Number(group[gp].text.textRange.characterAttributes.size)*0.75);
      var changed=true;
      while(changed){
        changed=false;
        for(var gi=0;gi<group.length;gi+=1){
          var member=group[gi],size=Number(member.text.textRange.characterAttributes.size),memberFloor=member.floor;
          if(!boundsFit(member.bounds,boxBounds,size*Number(member.entry.paddingMultiple))&&size-0.5>=memberFloor){
            member.text.textRange.characterAttributes.size=size-0.5;
            refreshTextBounds(member);
            repairCount+=1;changed=true;
          }
        }
        if(changed)repairCount+=centerGroup(group,boxBounds);
      }
    }
    for(var gf=0;gf<group.length;gf+=1){
      var finalSize=Number(group[gf].text.textRange.characterAttributes.size);
      var finalBounds=refreshTextBounds(group[gf]);
      if(!boundsFit(finalBounds,boxBounds,finalSize*Number(group[gf].entry.paddingMultiple)))issues.push('TEXT_CONTAINER_OVERFLOW:'+group[gf].entry.id);
    }
  }
  for(var rf=0;rf<resolved.length;rf+=1){if(Number(resolved[rf].text.textRange.characterAttributes.size)<8.0-0.01)issues.push('FONT_BELOW_MINIMUM:'+resolved[rf].entry.id);}

  // Snapshot obstacle geometry once (obstacles are immutable during text audit).
  var obstacleItems=[];
  for(var oi=0;oi<c.obstacles.length;oi+=1){
    var oe=c.obstacles[oi];
    for(var on=0;on<oe.objectNames.length;on+=1){
      var nativeObstacle=itemsByName[oe.objectNames[on]]||null;
      if(nativeObstacle===null)continue;
      var segments=null;
      if(oe.role==='connector'&&nativeObstacle.typename==='PathItem'){
        segments=[];
        try{
          var pts=nativeObstacle.pathPoints;
          for(var pi=1;pi<pts.length;pi+=1){
            var a=pts[pi-1].anchor,z=pts[pi].anchor;
            segments.push([a[0],a[1],z[0],z[1]]);
          }
        }catch(ignorePath){}
      }
      obstacleItems.push({entry:oe,item:nativeObstacle,bounds:bounds(nativeObstacle),segments:segments});
    }
  }
  function overlapAllowed(textEntry,obstacleEntry){
    if(obstacleEntry.id===textEntry.containerId)return true;
    for(var i=0;i<textEntry.allowedOverlapIds.length;i++)if(textEntry.allowedOverlapIds[i]===obstacleEntry.id)return true;
    for(var j=0;j<obstacleEntry.allowedOverlapIds.length;j++)if(obstacleEntry.allowedOverlapIds[j]===textEntry.id)return true;
    return !!(textEntry.layoutGroup&&textEntry.layoutGroup===obstacleEntry.layoutGroup&&obstacleEntry.role==='frame');
  }
  function collidesWithGraphicBounds(textEntry,tb){
    for(var i=0;i<obstacleItems.length;i++){
      var o=obstacleItems[i];
      if(!overlapAllowed(textEntry,o.entry)&&obstacleHits(tb,o))return o;
    }
    return null;
  }
  function textOverlapAllowed(first,second){
    for(var i=0;i<first.allowedOverlapIds.length;i++)if(first.allowedOverlapIds[i]===second.id)return true;
    for(var j=0;j<second.allowedOverlapIds.length;j++)if(second.allowedOverlapIds[j]===first.id)return true;
    return false;
  }
  function collidesWithTextBounds(resolvedItem,tb){
    for(var i=0;i<resolved.length;i++){
      var other=resolved[i];
      if(other===resolvedItem||textOverlapAllowed(resolvedItem.entry,other.entry))continue;
      if(intersects(tb,other.bounds))return other;
    }
    return null;
  }

  var artboard=app.activeDocument.artboards[app.activeDocument.artboards.getActiveArtboardIndex()].artboardRect;
  var directions=[[0,1],[0,-1],[1,0],[-1,0],[1,1],[-1,1],[1,-1],[-1,-1]];
  for(var cr=0;cr<resolved.length;cr+=1){
    var candidate=resolved[cr];
    var collision=collidesWithGraphicBounds(candidate.entry,candidate.bounds);
    var textCollision=collidesWithTextBounds(candidate,candidate.bounds);
    var isSingleBoxed=candidate.box!==null&&groups[candidate.entry.containerObjectName].length===1;
    var isFreeLabel=candidate.box===null&&!candidate.entry.containerObjectName;
    if((collision!==null||textCollision!==null)&&c.repairText&&(isSingleBoxed||isFreeLabel)){
      var candSize=Number(candidate.text.textRange.characterAttributes.size);
      var step=Math.max(2,candSize*0.5),moved=false;
      var ownerBounds=isSingleBoxed?boxBoundsMap[candidate.entry.containerObjectName]:null;
      var baseBounds=candidate.bounds;
      for(var ring=1;ring<=6&&!moved;ring+=1){
        for(var di=0;di<directions.length;di+=1){
          var dx=directions[di][0]*step*ring,dy=directions[di][1]*step*ring;
          var trialB=shiftBounds(baseBounds,dx,dy);
          var insideArtboard=trialB.l>=artboard[0]+2&&trialB.r<=artboard[2]-2&&trialB.t<=artboard[1]-2&&trialB.b>=artboard[3]+2;
          var insideOwner=isFreeLabel||boundsFit(trialB,ownerBounds,candSize*Number(candidate.entry.paddingMultiple));
          if(insideArtboard&&insideOwner&&collidesWithGraphicBounds(candidate.entry,trialB)===null&&collidesWithTextBounds(candidate,trialB)===null){
            candidate.text.translate(dx,dy);
            var actualB=refreshTextBounds(candidate);
            var actualInside=actualB.l>=artboard[0]+2&&actualB.r<=artboard[2]-2&&actualB.t<=artboard[1]-2&&actualB.b>=artboard[3]+2;
            var actualOwner=isFreeLabel||boundsFit(actualB,ownerBounds,candSize*Number(candidate.entry.paddingMultiple));
            if(actualInside&&actualOwner&&collidesWithGraphicBounds(candidate.entry,actualB)===null&&collidesWithTextBounds(candidate,actualB)===null){
              repairCount+=1;moved=true;break;
            }
            candidate.text.translate(-dx,-dy);
            refreshTextBounds(candidate);
          }
        }
      }
      if(!moved&&isFreeLabel){
        var originalSize=candSize,trialSize=originalSize,freeFloor=Math.max(8,originalSize*0.75);
        while(trialSize-0.5>=freeFloor&&!moved){
          trialSize-=0.5;candidate.text.textRange.characterAttributes.size=trialSize;
          var shrunkBase=refreshTextBounds(candidate);
          if(collidesWithGraphicBounds(candidate.entry,shrunkBase)===null&&collidesWithTextBounds(candidate,shrunkBase)===null){repairCount+=1;moved=true;break;}
          for(var shrinkRing=1;shrinkRing<=6&&!moved;shrinkRing+=1){
            for(var shrinkDirection=0;shrinkDirection<directions.length;shrinkDirection+=1){
              var sdx=directions[shrinkDirection][0]*Math.max(2,trialSize*0.5)*shrinkRing,sdy=directions[shrinkDirection][1]*Math.max(2,trialSize*0.5)*shrinkRing;
              var sb=shiftBounds(shrunkBase,sdx,sdy);
              var sInside=sb.l>=artboard[0]+2&&sb.r<=artboard[2]-2&&sb.t<=artboard[1]-2&&sb.b>=artboard[3]+2;
              if(sInside&&collidesWithGraphicBounds(candidate.entry,sb)===null&&collidesWithTextBounds(candidate,sb)===null){
                candidate.text.translate(sdx,sdy);
                var realSB=refreshTextBounds(candidate);
                var realSInside=realSB.l>=artboard[0]+2&&realSB.r<=artboard[2]-2&&realSB.t<=artboard[1]-2&&realSB.b>=artboard[3]+2;
                if(realSInside&&collidesWithGraphicBounds(candidate.entry,realSB)===null&&collidesWithTextBounds(candidate,realSB)===null){
                  repairCount+=1;moved=true;break;
                }
                candidate.text.translate(-sdx,-sdy);
                refreshTextBounds(candidate);
              }
            }
          }
        }
        if(!moved){candidate.text.textRange.characterAttributes.size=originalSize;refreshTextBounds(candidate);}
      }
      collision=collidesWithGraphicBounds(candidate.entry,candidate.bounds);
    }
    if(collision!==null)issues.push('TEXT_GRAPHIC_OVERLAP:'+candidate.entry.id+':'+collision.entry.id);
  }
  // Authoritative final pairwise check using freshly measured native bounds once per text frame.
  var finalTextBounds=[];
  for(var fi=0;fi<resolved.length;fi+=1){finalTextBounds.push(refreshTextBounds(resolved[fi]));}
  for(var a=0;a<resolved.length;a+=1){
    var fb=finalTextBounds[a],ea=resolved[a].entry;
    for(var z=a+1;z<resolved.length;z+=1){
      var ez=resolved[z].entry;
      if(textOverlapAllowed(ea,ez))continue;
      var sb=finalTextBounds[z];
      var iw=Math.min(fb.r,sb.r)-Math.max(fb.l,sb.l),ih=Math.min(fb.t,sb.t)-Math.max(fb.b,sb.b);
      if(iw>0.5&&ih>0.5)issues.push('TEXT_TEXT_OVERLAP:'+ea.id+':'+ez.id);
    }
  }
  return (issues.length?'FAIL':'PASS')+'|repairs='+repairCount+'|issues='+issues.join(',');
}());
"@

$result = [string]$Illustrator.DoJavaScript($script)
if ($result.StartsWith('ERROR|')) { throw $result }
$parts = $result -split '\|'
$status = $parts[0]
$repairCount = 0
$issueValues = @()
foreach ($part in $parts[1..($parts.Count - 1)]) {
    if ($part.StartsWith('repairs=')) { $repairCount = [int]$part.Substring(8) }
    if ($part.StartsWith('issues=')) {
        $rawIssues = $part.Substring(7)
        if (-not [string]::IsNullOrWhiteSpace($rawIssues)) { $issueValues = @($rawIssues -split ',') }
    }
}
$report = [ordered]@{
    schema_version = '1.0'
    status = $status
    root_group_name = $RootGroupName
    cache_path = $cacheFile
    approved_svg = $svgFile
    checked_text_count = $entries.Count
    repair_count = $repairCount
    unresolved_count = $issueValues.Count
    issues = $issueValues
    diagnostics = @($issueValues | ForEach-Object { ConvertTo-CellLctLayoutDiagnostic -Issue $_ })
}
$reportDirectory = Split-Path -Parent $reportFile
if ($reportDirectory) { New-Item -ItemType Directory -Force -Path $reportDirectory | Out-Null }
$report | ConvertTo-Json -Depth 8 | Set-Content -LiteralPath $reportFile -Encoding UTF8
Write-Output ("LAYOUT_POSTFLIGHT|status={0}|repairs={1}|unresolved={2}|report={3}" -f $status, $repairCount, $issueValues.Count, $reportFile)
if ($status -ne 'PASS') { exit 2 }
