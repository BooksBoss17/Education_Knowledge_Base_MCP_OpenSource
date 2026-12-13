// Optional local WMV/AVI -> MP4 conversion with Windows' media components.
// Only disposable copies are passed to this program. It never activates the slide's OLE objects.
using System;
using System.IO;
using System.Threading;
using Windows.Foundation;
using Windows.Storage;
using Windows.Media.MediaProperties;
using Windows.Media.Transcoding;

internal static class StudioVideo {
    [MTAThread]
    public static int Main(string[] args) {
        try {
            if(args.Length!=2) return 2;
            ConvertLocal(args[0],args[1]);
            return 0;
        } catch(Exception e) {
            Console.Error.WriteLine(e.GetType().Name+" "+e.HResult.ToString("X8")+" "+e.Message);
            return 1;
        }
    }
    private static void Wait(IAsyncInfo task) {
        while(task.Status==AsyncStatus.Started) Thread.Sleep(25);
        if(task.Status==AsyncStatus.Error) throw task.ErrorCode;
        if(task.Status!=AsyncStatus.Completed) throw new InvalidOperationException("Media conversion canceled");
    }
    private static T Get<T>(IAsyncOperation<T> task) {
        Wait(task);
        return task.GetResults();
    }
    private static void ConvertLocal(string input, string output) {
        string folder=Path.GetDirectoryName(Path.GetFullPath(output));
        if(Path.GetDirectoryName(Path.GetFullPath(input))!=folder ||
           Path.GetExtension(output)!=".mp4" || new Uri(input).IsUnc || File.Exists(output))
            throw new ArgumentException("Invalid media paths");
        var file=Get(StorageFile.GetFileFromPathAsync(Path.GetFullPath(input)));
        var source=Get(MediaEncodingProfile.CreateFromFileAsync(file));
        if(source.Video==null) throw new InvalidDataException("No video");
        var size=source.Video;
        if(size.Width<2 || size.Height<2 || size.Width>8192 || size.Height>8192)
            throw new InvalidDataException("Invalid dimensions");
        var properties=Get(file.Properties.GetVideoPropertiesAsync());
        var preset=MediaEncodingProfile.CreateMp4(VideoEncodingQuality.HD720p);
        preset.Video.Width=size.Width & ~1u;
        preset.Video.Height=size.Height & ~1u;
        if(size.FrameRate.Numerator>0 && size.FrameRate.Denominator>0) {
            preset.Video.FrameRate.Numerator=size.FrameRate.Numerator;
            preset.Video.FrameRate.Denominator=size.FrameRate.Denominator;
        }
        preset.Video.Bitrate=(uint)Math.Min(16000000d, Math.Max(1500000d,
                         Math.Max(size.Bitrate*1.4,size.Width*size.Height*3.5)));
        if(source.Audio==null) preset.Audio=null;
        var dest=Get(StorageFolder.GetFolderFromPathAsync(folder));
        var target=Get(dest.CreateFileAsync(Path.GetFileName(output),CreationCollisionOption.FailIfExists));
        var transcoder=new MediaTranscoder();
        transcoder.HardwareAccelerationEnabled=false;
        var job=Get(transcoder.PrepareFileTranscodeAsync(file,target,preset));
        if(!job.CanTranscode) throw new InvalidDataException(job.FailureReason.ToString());
        var action=job.TranscodeAsync(); Wait(action); action.GetResults();
        var saved=Get(target.Properties.GetVideoPropertiesAsync());
        var profile=Get(MediaEncodingProfile.CreateFromFileAsync(target));
        if(profile.Video==null || (source.Audio!=null && profile.Audio==null) ||
           saved.Duration.TotalSeconds<=0 || Math.Abs((properties.Duration-saved.Duration).TotalSeconds)>1.5)
            throw new InvalidDataException("Video verification failed");
        Console.WriteLine("{0}x{1} {2:0.000}s -> {3:0.000}s audio={4}",
             size.Width,size.Height,properties.Duration.TotalSeconds,saved.Duration.TotalSeconds,source.Audio!=null);
    }
}
