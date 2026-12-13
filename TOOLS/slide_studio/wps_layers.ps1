param([Parameter(Mandatory)][string]$Source,[Parameter(Mandatory)][string]$Output)
$ErrorActionPreference='Stop'
$cancelRequest=Join-Path $Output 'cancel.request'
function Assert-ConversionActive {
    if([IO.File]::Exists($cancelRequest)){throw 'Conversion cancelled'}
}
$existing=@(Get-Process wps,wpp -ErrorAction SilentlyContinue | ForEach-Object Id)
Add-Type -TypeDefinition 'using System; using System.Runtime.InteropServices; public class StudioWindow { [DllImport("user32.dll")] public static extern uint GetWindowThreadProcessId(IntPtr hwnd,out uint id); }'
Add-Type -TypeDefinition ([IO.File]::ReadAllText((Join-Path (Split-Path $env:ST_SCRIPT) 'StudioMatte.cs'))) -ReferencedAssemblies System.Drawing
$app=$null
$deck=$null
$parallelLayers=$env:ST_PPT_MODE -ceq 'parallel'
function SetLayerBounds($entry,$bounds) {
    if($bounds.Count -eq 4){
        $entry.item.asset=$entry.layer
        $entry.item.ink=@(($bounds[0]*$w/$pw),($bounds[1]*$h/$ph),($bounds[2]*$w/$pw),($bounds[3]*$h/$ph))
    }
}
function CompleteLayer($pending) {
    $bounds=$pending.task.GetAwaiter().GetResult()
    SetLayerBounds $pending.entry $bounds
}
function ReadNativeLines($shape,$range) {
    if($shape.TextFrame.Orientation -ne 1 -or $shape.Rotation -ne 0 -or $range.Length -gt 16000){return}
    $lineCount=[int]$range.Lines().Count
    if(!$lineCount -or $lineCount -gt 500){return}
    $out=New-Object System.Collections.ArrayList
    $total=0
    for($j=1;$j -le $lineCount;$j++){
        $line=$range.Lines($j,1)
        $text=([string]$line.Text).TrimEnd([char[]]@(13,10,11))
        if(!$text.Trim()){continue}
        $start=[int]$line.Start
        if([int]$line.ParagraphFormat.Bullet.Visible -ne 0){return}
        $runs=New-Object System.Collections.ArrayList
        $count=[int]$line.Runs().Count
        $total+=$count
        if(!$count -or $total -gt 1500){return}
        for($k=1;$k -le $count;$k++){
            $part=$line.Runs($k,1)
            # WPS can return the full style run across a soft line break.
            $first=[int]$part.Start
            $from=[Math]::Max($start,$first)
            $until=[Math]::Min($start+$text.Length,$first+[int]$part.Length)
            if($until -le $from){continue}
            if($first -ne $from -or $part.Length -ne $until-$from){
                $part=$range.Characters($from,($until-$from))
            }
            $label=([string]$part.Text).TrimEnd([char[]]@(13,10,11))
            if(!$label.Length){continue}
            $font=$part.Font
            $rgb=[int]$font.Color.RGB
            $size=[double]$font.Size
            $width=[double]$part.BoundWidth
            if($size -le 0 -or $rgb -lt 0 -or $width -lt 0){return}
            $family=[string]$font.Name
            if(!$family -or $label -match '[\u2e80-\u9fff\uf900-\ufaff]'){
                $east=[string]$font.NameFarEast
                if($east){$family=$east}
            }
            $color=('#{0:X2}{1:X2}{2:X2}' -f ($rgb -band 255),(($rgb -shr 8) -band 255),(($rgb -shr 16) -band 255))
            [void]$runs.Add(@{text=$label;x=[double]$part.BoundLeft;y=[double]$part.BoundTop;w=$width;h=[double]$part.BoundHeight;
                font=$family;size=$size;color=$color;bold=([int]$font.Bold -eq -1);italic=([int]$font.Italic -eq -1);
                underline=([int]$font.Underline -eq -1);shift=[double]$font.BaselineOffset})
        }
        if(($runs.text -join '') -cne $text){return}
        [void]$out.Add(@{top=[double]$line.BoundTop;spacing=[double]$line.ParagraphFormat.SpaceWithin;
            relative=([int]$line.ParagraphFormat.LineRuleWithin -eq -1);runs=$runs.ToArray()})
    }
    if(!$out.Count){return}
    return @{lines=$out.ToArray();align=[int]$range.ParagraphFormat.Alignment}
}
function ReadTextUnits($obj,$shape,$unit) {
    if (!$obj.text) {return}
    if (!$obj.units){$obj.units=@{}}
    if ($obj.units.ContainsKey($unit)){return}
    try {
        $range=$shape.TextFrame.TextRange
        $count=if($unit -eq 'word'){[int]$range.Words().Count}else{[int]$range.Length}
        $boxes=@()
        if($count -le 1024){
            for($j=1;$j -le $count;$j++){
                if($unit -eq 'word'){$part=$range.Words($j,1)}else{$part=$range.Characters($j,1)}
                if (([string]$part.Text).Trim() -and $part.BoundWidth -gt 0 -and $part.BoundHeight -gt 0){
                    $boxes+=,@([double]$part.BoundLeft,[double]$part.BoundTop,[double]$part.BoundWidth,[double]$part.BoundHeight)
                }
                if($boxes.Count -gt 500){break}
            }
        }
        if($boxes.Count -in 1..500){$obj.units[$unit]=$boxes}
    } catch {}
}
function HasEmbeddedMember($group) {
    for ($j=1;$j -le $group.GroupItems.Count;$j++){
        $child=$group.GroupItems.Item($j)
        if($child.Type -in 7,10,16 -or ($child.Type -eq 6 -and (HasEmbeddedMember $child))){return $true}
    }
    return $false
}
function AddLeaves($shape,$ancestors,$layers) {
    if($shape.Type -eq 6){
        $next=$ancestors + ,$shape
        for($j=1;$j -le $shape.GroupItems.Count;$j++){AddLeaves $shape.GroupItems.Item($j) $next $layers}
    }else{
        [void]$layers.Add(@{shape=$shape;parents=$ancestors})
    }
}
try {
    Assert-ConversionActive
    $app=New-Object -ComObject KWPP.Application
    [uint32]$owner=0
    try {[void][StudioWindow]::GetWindowThreadProcessId([IntPtr]$app.HWND,[ref]$owner)} catch {}
    try {$app.AutomationSecurity=3} catch {}
    Assert-ConversionActive
    $deck=$app.Presentations.Open($Source,-1,0,0)
    Assert-ConversionActive
    if ([IO.Path]::GetExtension($Source) -ieq '.ppt') {
        $upgraded=Join-Path $Output 'legacy.pptx'
        try {
            $deck.SaveCopyAs($upgraded,24)
            $converted=$app.Presentations.Open($upgraded,-1,0,0)
            $deck.Close()
            [void][Runtime.InteropServices.Marshal]::FinalReleaseComObject($deck)
            $deck=$converted
        } catch {if(Test-Path -LiteralPath $upgraded){Remove-Item -LiteralPath $upgraded}}
    }
    $w=[double]$deck.PageSetup.SlideWidth
    $h=[double]$deck.PageSetup.SlideHeight
    # Target UHD on the long edge, including rotated/portrait decks. Keep the
    # presentation's point coordinates independent of raster dimensions.
    $scale=3840.0/[Math]::Max($w,$h)
    $pw=[Math]::Max(1,[int][Math]::Round($w*$scale))
    $ph=[Math]::Max(1,[int][Math]::Round($h*$scale))
    $pages=@()
    $plan=Join-Path $Output 'groups.json'
    if($upgraded -and (Test-Path -LiteralPath $upgraded) -and $env:ST_PYTHON){
        Assert-ConversionActive
        # Legacy PPTs use the same text safety checks after WPS's private upgrade.
        & $env:ST_PYTHON -B -X utf8 (Join-Path (Split-Path $env:ST_SCRIPT) 'pptx_media.py') $upgraded $plan
        if($LASTEXITCODE -ne 0){throw 'Could not read converted presentation layout'}
    }
    $groups=if(Test-Path -LiteralPath $plan){Get-Content -LiteralPath $plan -Encoding UTF8 -Raw | ConvertFrom-Json}
    $pageCount=$deck.Slides.Count
    foreach($slide in $deck.Slides){
        Assert-ConversionActive
        $n=$slide.SlideIndex
        [Console]::Out.WriteLine("KEYE page $n $pageCount 0 0")
        $ref="page-$n.png"
        $slide.Export((Join-Path $Output $ref),'PNG',$pw,$ph)
        $items=@()
        $visible=@()
        $layers=New-Object System.Collections.ArrayList
        for ($idx=1;$idx -le $slide.Shapes.Count;$idx++) {
            Assert-ConversionActive
            $shape=$slide.Shapes.Item($idx)
            if($shape.Type -eq 6 -and (($groups -and $groups."$n".groups -contains [string]$shape.Id) -or (HasEmbeddedMember $shape))){
                AddLeaves $shape @() $layers
            }else{[void]$layers.Add(@{shape=$shape;parents=@()})}
        }
        $countLayers=$layers.Count
        foreach($leaf in $layers){
            Assert-ConversionActive
            $shape=$leaf.shape
            $originalVisibility=[int]$shape.Visible
            $sid=[string]$shape.Id
            $layer="object-$n-$sid.png"
            $o=@{id="s$n-$sid";name=[string]$shape.Name; x=[double]$shape.Left;y=[double]$shape.Top;w=[Math]::Max(1,[double]$shape.Width);h=[Math]::Max(1,[double]$shape.Height);rotation=[double]$shape.Rotation;z=[int]$shape.ZOrderPosition;type=[int]$shape.Type;text='';fontSize=18}
            try {if($shape.HasTextFrame -and $shape.TextFrame.HasText){$o.text=[string]$shape.TextFrame.TextRange.Text;$v=$shape.TextFrame.TextRange.Font.Size;if($v -gt 0){$o.fontSize=[double]$v}}} catch {}
            try {$o.geometry=[int]$shape.AutoShapeType} catch {}
            try {
                if ($shape.HasTable) {
                    $rows=@()
                    for($row=1;$row -le $shape.Table.Rows.Count;$row++){
                        $cells=@()
                        for($col=1;$col -le $shape.Table.Columns.Count;$col++){
                            $cells += [string]$shape.Table.Cell($row,$col).Shape.TextFrame.TextRange.Text
                        }
                        $rows+=($cells -join [char]9)
                    }
                    $o.text=$rows -join [Environment]::NewLine
                }
            } catch {}
            try {
                if($shape.HasTextFrame -and $shape.TextFrame.HasText){
                    $font=$shape.TextFrame.TextRange.Font
                    $o.font=[string]$font.Name
                    $o.bold=([int]$font.Bold -eq -1)
                    $rgb=[int]$font.Color.RGB
                    if($rgb -ge 0){$o.color=('#{0:X2}{1:X2}{2:X2}' -f ($rgb -band 255),(($rgb -shr 8) -band 255),(($rgb -shr 16) -band 255))}
                }
            } catch {}
            $o.z=$items.Count+1
            if($leaf.parents.Count){$o.groups=@(foreach($ancestor in $leaf.parents){"s$n-$($ancestor.Id)"})}
            $items+= $o
            if($originalVisibility -eq 0){$o.hidden=$true}
            if ($o.text -and $shape.HasTextFrame) {
                try {
                    $range=$shape.TextFrame.TextRange
                    $count=[int]$range.Lines().Count
                    $lines=@(for($j=1;$j -le $count;$j++){
                        ([string]$range.Lines($j,1).Text).TrimEnd([char[]]@(13,10,11))
                    })
                    if (($lines -join '').Trim() -and (($lines -join '') -replace '\s','') -ceq ($o.text -replace '\s','')) {$o.lines=$lines}
                    $paragraphs=@()
                    $count=[int]$range.Paragraphs().Count
                    if($count -gt 1 -and $count -le 500){
                        for($j=1;$j -le $count;$j++){
                            $paragraph=$range.Paragraphs($j,1)
                            $paragraphs+=,@([double]$paragraph.BoundLeft,[double]$paragraph.BoundTop,[double]$paragraph.BoundWidth,[double]$paragraph.BoundHeight)
                        }
                        $o.units=@{paragraph=$paragraphs}
                    }
                } catch {}
            }
            if($groups -and $groups."$n".units){
                foreach($unit in $groups."$n".units."$sid"){ReadTextUnits $o $shape $unit}
            }
            if($o.lines -and !$o.hidden -and !$leaf.parents.Count -and $o.type -in 1,5,17,14 -and
               $groups -and $groups."$n".textShapes -contains $sid){
                try {
                    $decorated=($shape.Fill.Visible -ne 0 -or $shape.Line.Visible -ne 0)
                    if(!$decorated -and $o.rotation -ne 0){
                        try{
                            $shape.Rotation=0
                            $layout=ReadNativeLines $shape $shape.TextFrame.TextRange
                        }finally{$shape.Rotation=$o.rotation}
                    }else{$layout=ReadNativeLines $shape $shape.TextFrame.TextRange}
                    if($layout){
                        $o.decoration=$decorated
                        $o.native=$layout
                    }
                }catch { $o.Remove('native') }
            }
            $visible+=@{shape=$shape;original=$originalVisibility;item=$o;layer=$layer}
            [Console]::Out.WriteLine("KEYE scan $n $pageCount $($items.Count) $countLayers")
        }
        # Capture the timeline before changing any text in the disposable WPS copy.
        $seq=@()
        try {
            foreach($effect in $slide.TimeLine.MainSequence){
                $step=@{target="s$n-$($effect.Shape.Id)";effect=[int]$effect.EffectType;exit=[bool]$effect.Exit;trigger=[int]$effect.Timing.TriggerType;duration=[double]$effect.Timing.Duration;delay=[double]$effect.Timing.TriggerDelayTime}
                try {$step.direction=[int]$effect.EffectParameters.Direction} catch {}
                try {$step.textUnit=[int]$effect.EffectInformation.TextUnitEffect} catch {}
                if($step.effect -eq 0 -or ($step.effect -ge 86 -and $step.effect -le 149)){
                    foreach($behavior in $effect.Behaviors){try {if($behavior.MotionEffect.Path){$step.path=[string]$behavior.MotionEffect.Path}} catch {}}
                }
                if ($step.textUnit -in 1,2) {
                    $obj=$items | Where-Object id -eq $step.target | Select-Object -First 1
                    if ($obj -and $obj.text) {
                        $unit=if ($step.textUnit -eq 1) {'char'} else {'word'}
                        ReadTextUnits $obj $effect.Shape $unit
                    }
                }
                $seq+=$step
            }
        } catch {$seq+=@{error='sequence unavailable'}}
        $transition=0
        try {$transition=[int]$slide.SlideShowTransition.EntryEffect} catch {}
        $seconds=0.3
        try {if($null -ne $slide.SlideShowTransition.Duration){$seconds=[double]$slide.SlideShowTransition.Duration}} catch {}
        $pending=$null
        $bg="background-$n.png"
        try {
            foreach($entry in $visible){$entry.shape.Visible=0}
            $slide.Export((Join-Path $Output $bg),'PNG',$pw,$ph)
            $slide.FollowMasterBackground=0
            $slide.DisplayMasterShapes=0
            $fill=$slide.Background.Fill
            $fill.Visible=-1
            $fill.Solid()
            $slot=0
            $dark=Join-Path $Output 'matte-black.png'
            $light=Join-Path $Output 'matte-white.png'
            $processed=0
            foreach($entry in $visible){
                Assert-ConversionActive
                [Console]::Out.WriteLine("KEYE render $n $pageCount $processed $countLayers")
                $processed++
                if ($entry.original -eq 0) {continue}
                # This document is a private conversion copy and is never saved.
                # Retain only the shape behind the glyphs, not a second text image.
                if($entry.item.native -and !$entry.item.decoration){continue}
                if($entry.item.native){
                    try{
                        $entry.shape.TextFrame.AutoSize=0
                        $entry.shape.TextFrame.TextRange.Text=''
                        if(([string]$entry.shape.TextFrame.TextRange.Text).Trim()){
                            $entry.item.Remove('native')
                        }
                    }catch{
                        if(([string]$entry.shape.TextFrame.TextRange.Text).Trim()){$entry.item.Remove('native')}
                    }
                }
                if($parallelLayers){
                    # The producer owns one pair of files while the previous pair is processed.
                    $dark=Join-Path $Output "matte-black-$slot.png"
                    $light=Join-Path $Output "matte-white-$slot.png"
                }
                $entry.shape.Visible=-1
                $fill.ForeColor.RGB=0
                $slide.Export($dark,'PNG',$pw,$ph)
                $fill.ForeColor.RGB=16777215
                $slide.Export($light,'PNG',$pw,$ph)
                $entry.shape.Visible=0
                Assert-ConversionActive
                $dest=Join-Path $Output $entry.layer
                if($parallelLayers){
                    if($pending){
                        try{CompleteLayer $pending}finally{$pending=$null}
                        Assert-ConversionActive
                    }
                    $pending=@{entry=$entry;task=[StudioMatte]::Begin($dark,$light,$dest)}
                    $slot=1-$slot
                }else{
                    SetLayerBounds $entry ([StudioMatte]::Save($dark,$light,$dest))
                }
            }
        }finally{
            # Join before handing the page to Python, even on failure or cancellation.
            try{if($pending){CompleteLayer $pending}}
            finally{foreach($entry in $visible){$entry.shape.Visible=$entry.original}}
        }
        Assert-ConversionActive
        [Console]::Out.WriteLine("KEYE timing $n $pageCount $countLayers $countLayers")
        $pages+=@{page=$n;reference=$ref;background=$bg;elements=$items;sequence=$seq;transition=$transition;transitionDuration=$seconds}
    }
    @{width=$w;height=$h;slides=$pages}| ConvertTo-Json -Depth 14|Set-Content -LiteralPath (Join-Path $Output 'deck.json') -Encoding UTF8
}finally{
    if($deck){try{$deck.Saved=-1;$deck.Close()}finally{[void][Runtime.InteropServices.Marshal]::FinalReleaseComObject($deck)}}
    if($app){try{if($owner -and $existing -notcontains $owner -and !$app.Presentations.Count){$app.Quit()}}finally{[void][Runtime.InteropServices.Marshal]::FinalReleaseComObject($app)}}
}
