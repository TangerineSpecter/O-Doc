import ConfirmationModal from '../common/ConfirmationModal';
import type {useResourceCompression} from '../../hooks/useResourceCompression';
import {formatFileSize} from '../../utils/format';

export default function ResourceCompressionDialog({compression}: {
    compression: ReturnType<typeof useResourceCompression>;
}) {
    const {items, busy, processed, summary, close, run} = compression;
    return (
        <ConfirmationModal
            isOpen={items.length > 0}
            onClose={close}
            onConfirm={summary ? close : run}
            title={summary ? '压缩结果' : '压缩所选图片'}
            type="info"
            confirmText={summary ? '完成' : busy ? '正在压缩' : '确认压缩'}
            isLoading={busy}
            description={summary ? (
                <>
                    <p role="status">已压缩 {summary.compressed} 张，节省 {formatFileSize(summary.saved)}。</p>
                    {summary.issues.length > 0 && (
                        <ul className="scrollbar-hide mt-3 max-h-32 space-y-1 overflow-y-auto break-words">
                            {summary.issues.map((issue, index) => <li key={index}>{issue}</li>)}
                        </ul>
                    )}
                </>
            ) : (
                <>
                    <p>将 {items.length} 张图片转换为 WebP，共 {formatFileSize(items.reduce((sum, item) => sum + item.size, 0))}。保留显示尺寸，转换后较小的图片才会替换原文件。</p>
                    <p className="mt-2">文章等现有引用会使用压缩后的图片。普通图片使用高质量压缩，透明图片采用无损压缩。</p>
                    {busy && <p className="mt-3 font-medium" role="status">正在压缩，已处理 {processed}/{items.length} 张</p>}
                </>
            )}
        />
    );
}
