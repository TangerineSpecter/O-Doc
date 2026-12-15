import {Children, isValidElement, useRef, useState} from 'react';
import type {ComponentPropsWithoutRef, KeyboardEvent} from 'react';
import type {ExtraProps} from 'react-markdown';
import {ChevronLeft, ChevronRight, GalleryHorizontal, Rows3} from 'lucide-react';

export function VideoNoteSection({node: _node, children, ...props}: ComponentPropsWithoutRef<'section'> & ExtraProps) {
    if (props.className !== 'vn-gallery') return <section {...props}>{children}</section>;
    const slides = Children.toArray(children).filter(child => isValidElement<{'data-time': string}>(child));
    return <VideoGallery key={slides.map(slide => slide.props['data-time']).join('-')} slides={slides}/>;
}

function VideoGallery({slides}: {slides: React.ReactElement<{'data-time': string}>[]}) {
    const [page, setPage] = useState(0);
    const [all, setAll] = useState(false);
    const start = useRef<[number, number] | null>(null);
    const go = (offset: number) => setPage(current => Math.max(0, Math.min(slides.length - 1, current + offset)));
    function keys(event: KeyboardEvent) {
        if (all || !['ArrowLeft', 'ArrowRight'].includes(event.key)) return;
        event.preventDefault();
        go(event.key === 'ArrowLeft' ? -1 : 1);
    }
    return <section className="vn-gallery" aria-label="原视频图文精读" onKeyDown={keys}>
        {slides.length > 1 && <div className="vn-controls article-print-hidden">
            <button type="button" aria-label="上一张" disabled={all || !page} onClick={() => go(-1)}><ChevronLeft size={19}/></button>
            <div className="vn-times scrollbar-hide">
                {slides.map((slide, i) => {
                    const time = slide.props['data-time'];
                    return <button type="button" key={i} data-label={time} aria-label={`第${i + 1}张，${time}`}
                        aria-current={!all && i === page ? 'true' : undefined}
                        ref={button => {
                            if (!button || i !== page || all) return;
                            const bar = button.parentElement!;
                            bar.scrollLeft = button.offsetLeft - (bar.clientWidth - button.offsetWidth) / 2;
                        }}
                        onClick={() => {setPage(i); setAll(false);}}/>;
                })}
            </div>
            <button type="button" aria-label="下一张" disabled={all || page === slides.length - 1} onClick={() => go(1)}><ChevronRight size={19}/></button>
            <button type="button" aria-label={all ? '翻页查看' : '展开全部'} title={all ? '翻页查看' : '展开全部'}
                onClick={() => setAll(!all)}>{all ? <GalleryHorizontal size={18}/> : <Rows3 size={18}/>}</button>
        </div>}
        <div aria-live="polite" onTouchStart={event => {
            const touch = event.touches[0];
            start.current = event.touches.length === 1 ? [touch.clientX, touch.clientY] : null;
        }} onTouchEnd={event => {
            if (all || !start.current) return;
            const touch = event.changedTouches[0];
            const dx = touch.clientX - start.current[0];
            if (Math.abs(dx) > Math.max(48, Math.abs(touch.clientY - start.current[1]) * 1.5)) go(dx < 0 ? 1 : -1);
            start.current = null;
        }}>
            {slides.map((slide, i) => <div key={i} className="vn-page" aria-label={`第 ${i + 1} 张，共 ${slides.length} 张`}
                data-inactive={!all && i !== page || undefined}>{slide}</div>)}
        </div>
    </section>;
}
